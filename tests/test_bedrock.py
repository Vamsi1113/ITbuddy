"""Amazon Bedrock as the model provider: the Converse request Tobi builds, retries, fallbacks and pictures.
No real AWS call is made: the boto3 client is replaced by a fake."""
from __future__ import annotations

import pytest
from botocore.exceptions import ClientError, NoCredentialsError
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from agent import llm
from appconfig import cfg as real_cfg


def _reply(text: str) -> dict:
    return {"output": {"message": {"role": "assistant", "content": [{"text": text}]}}, "stopReason": "end_turn"}


def _error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": f"{code} happened"}}, "Converse")


class FakeBedrock:
    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = []

    def converse(self, **kw):
        self.calls.append(kw)
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


@pytest.fixture
def bedrock(monkeypatch):
    """provider = bedrock, two configured models, no sleeping between retries."""
    def cfg(*keys, default=None):
        if keys == ("model", "provider"):
            return "bedrock"
        if keys[:2] == ("model", "bedrock"):
            return {"region": "us-east-1", "name": "main-model", "fallback_name": "backup-model",
                    "fast_name": "fast-model", "max_tokens": 1000, "temperature": 0,
                    "fallback_to_ollama": False}.get(keys[2], default)
        return real_cfg(*keys, default=default)
    monkeypatch.setattr(llm, "cfg", cfg)
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    monkeypatch.delenv("AWS_REGION", raising=False)
    llm._cloud_client.cache_clear()
    yield
    llm._cloud_client.cache_clear()


def _use(monkeypatch, fake):
    monkeypatch.setattr(llm.BedrockChat, "client", lambda self: fake)


def test_active_client_is_bedrock(bedrock):
    assert isinstance(llm.get_cloud(), llm.BedrockChat)
    assert isinstance(llm.get_llm(), llm.BedrockChat)
    assert llm.fast_model() == "fast-model"
    assert "Amazon Bedrock" in llm.describe_model() and "main-model" in llm.describe_model()


def test_converse_request_shape_and_secret_removed(bedrock, monkeypatch):
    fake = FakeBedrock([_reply('{"agent": "network"}')])
    _use(monkeypatch, fake)
    out = llm.ask_json("You route requests.", "wifi drops, my password=Hunter2xyz",
                       lambda d: d if "agent" in d else (_ for _ in ()).throw(ValueError("no agent")))
    assert out == {"agent": "network"}
    call = fake.calls[0]
    assert call["modelId"] == "main-model"
    assert call["system"] == [{"text": "You route requests."}]
    assert call["messages"][0]["role"] == "user"
    assert "Hunter2xyz" not in call["messages"][0]["content"][0]["text"]
    assert call["inferenceConfig"] == {"maxTokens": 1000, "temperature": 0.0}


def test_turns_alternate(bedrock):
    system, msgs = llm.BedrockChat._to_converse(
        [SystemMessage("rules"), HumanMessage("one"), HumanMessage("two"), AIMessage("answer"), HumanMessage("three")])
    assert system == [{"text": "rules"}]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    assert [b["text"] for b in msgs[0]["content"]] == ["one", "two"]


def test_busy_is_retried_then_answers(bedrock, monkeypatch):
    fake = FakeBedrock([_error("ThrottlingException"), _reply("hello")])
    _use(monkeypatch, fake)
    assert llm.BedrockChat().invoke([HumanMessage("hi")]).content == "hello"
    assert [c["modelId"] for c in fake.calls] == ["main-model", "main-model"]


def test_refused_model_moves_to_backup(bedrock, monkeypatch):
    fake = FakeBedrock([_error("AccessDeniedException"), _reply("from backup")])
    _use(monkeypatch, fake)
    client = llm.BedrockChat()
    assert client.invoke([HumanMessage("hi")]).content == "from backup"
    assert client.last_model == "backup-model"


def test_preferred_model_goes_first(bedrock, monkeypatch):
    fake = FakeBedrock([_reply("quick")])
    _use(monkeypatch, fake)
    llm._invoke([HumanMessage("hi")], model="fast-model")
    assert fake.calls[0]["modelId"] == "fast-model"


def test_all_models_fail_gives_clear_error(bedrock, monkeypatch):
    fake = FakeBedrock([_error("ValidationException"), _error("ResourceNotFoundException")])
    _use(monkeypatch, fake)
    with pytest.raises(llm.ModelError) as e:
        llm._invoke([HumanMessage("hi")])
    assert "ResourceNotFoundException" in str(e.value)


def test_no_credentials_says_what_to_set(bedrock, monkeypatch):
    _use(monkeypatch, FakeBedrock([NoCredentialsError()]))
    with pytest.raises(llm.ModelError) as e:
        llm.BedrockChat().invoke([HumanMessage("hi")])
    assert "AWS_BEARER_TOKEN_BEDROCK" in str(e.value)


def test_cloud_failure_falls_back_to_local_model(bedrock, monkeypatch):
    base = llm.cfg
    monkeypatch.setattr(llm, "cfg", lambda *k, default=None: True if k == ("model", "bedrock", "fallback_to_ollama")
                        else base(*k, default=default))
    _use(monkeypatch, FakeBedrock([_error("ValidationException"), _error("ValidationException")]))

    class LocalModel:
        def invoke(self, messages):
            return type("R", (), {"content": "local answer"})()
    monkeypatch.setattr(llm, "get_ollama", lambda: LocalModel())
    assert llm._invoke([HumanMessage("hi")]).content == "local answer"


def test_picture_goes_as_an_image_block(bedrock, monkeypatch):
    fake = FakeBedrock([_reply('{"say": "Click Next."}')])
    _use(monkeypatch, fake)
    text = llm.ask_image("guide rules", "what next?", b"\xff\xd8jpeg")
    assert text == '{"say": "Click Next."}'
    call = fake.calls[0]
    assert call["modelId"] == "fast-model"
    blocks = call["messages"][0]["content"]
    assert blocks[0] == {"text": "what next?"}
    assert blocks[1] == {"image": {"format": "jpeg", "source": {"bytes": b"\xff\xd8jpeg"}}}
