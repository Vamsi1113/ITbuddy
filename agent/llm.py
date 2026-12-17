"""Model access from config: NVIDIA-hosted Nemotron/Kimi (OpenAI-compatible API), Amazon Bedrock (Converse API,
Claude and the other Bedrock models) or local Ollama, plus a JSON helper with the malformed-output retry (FR-19).

Provider choice is `model.provider` in config.yaml ("nvidia", "bedrock" or "ollama"). With the NVIDIA provider the
key is read from the environment variable named in `model.nvidia.api_key_env`; with Bedrock, boto3 reads
AWS_BEARER_TOKEN_BEDROCK (or the usual AWS keys). Put them in .env, never in code.
Everything sent to the cloud first goes through safety.redact, so passwords, tokens and keys never leave.
If the cloud is unreachable and `model.<provider>.fallback_to_ollama` is true, the local model answers instead.
"""
from __future__ import annotations

import json
import os
import re
import time
from functools import lru_cache
from types import SimpleNamespace
from typing import Callable

import requests
from langchain_core.messages import HumanMessage, SystemMessage

from appconfig import cfg
from safety.redact import redact


class ModelError(Exception):
    """The model could not be reached, or kept returning malformed output."""


class MalformedOutput(ModelError):
    """The model answered, but not in the required format, even after the retries."""


# ---------------------------------------------------------------------------
# Local model (Ollama)
# ---------------------------------------------------------------------------
@lru_cache(maxsize=1)
def get_ollama():
    from langchain_ollama import ChatOllama   # imported lazily: not needed when the cloud provider is used
    kwargs = dict(
        model=cfg("model", "name"),
        base_url=cfg("model", "base_url"),
        temperature=cfg("model", "temperature", default=0),
        num_ctx=cfg("model", "num_ctx", default=4096),
        format="json",
        client_kwargs={"timeout": cfg("model", "request_timeout_seconds", default=180)},
    )
    if cfg("model", "reasoning") is not None:
        kwargs["reasoning"] = cfg("model", "reasoning")
    return ChatOllama(**kwargs)


# ---------------------------------------------------------------------------
# Cloud model (NVIDIA API catalogue, OpenAI-compatible chat completions)
# ---------------------------------------------------------------------------
class NvidiaChat:
    """Minimal chat client: .invoke(messages) -> object with .content. Retries rate limits and 5xx errors."""

    def __init__(self) -> None:
        self.base_url = str(cfg("model", "nvidia", "base_url", default="https://integrate.api.nvidia.com/v1")).rstrip("/")
        self.models = [m for m in [cfg("model", "nvidia", "name"), cfg("model", "nvidia", "fallback_name")] if m]
        self.key_env = cfg("model", "nvidia", "api_key_env", default="NVIDIA_API_KEY")
        self.max_tokens = int(cfg("model", "nvidia", "max_tokens", default=4096))
        self.temperature = cfg("model", "nvidia", "temperature", default=0)
        self.timeout = int(cfg("model", "request_timeout_seconds", default=180))
        self.extra = cfg("model", "nvidia", "extra_body", default=None) or {}
        self.last_model = ""

    def _headers(self) -> dict:
        key = os.environ.get(self.key_env, "")
        if not key:
            raise ModelError(f"No API key: set {self.key_env} in the .env file next to config.yaml")
        return {"Authorization": f"Bearer {key}", "Accept": "application/json"}

    @staticmethod
    def _to_dicts(messages) -> list[dict]:
        role = {"system": "system", "human": "user", "ai": "assistant"}
        out = []
        for m in messages:
            text, _ = redact(str(m.content))            # secrets never leave this machine
            out.append({"role": role.get(m.type, "user"), "content": text})
        return out

    def invoke(self, messages, model: str | None = None):
        """model: try this model first (for example a faster one for quick steps), then the configured ones."""
        body = {"messages": self._to_dicts(messages), "max_tokens": self.max_tokens,
                "temperature": self.temperature, "stream": False, **self.extra}
        last = "no model configured"
        for model in ([model] if model else []) + [m for m in self.models if m != model]:
            for attempt in range(4):
                try:
                    r = requests.post(f"{self.base_url}/chat/completions", headers=self._headers(),
                                      json={**body, "model": model}, timeout=self.timeout)
                except requests.RequestException as e:
                    last = f"{type(e).__name__}: {str(e)[:150]}"
                    time.sleep(1 + attempt)
                    continue
                if r.status_code == 429 or r.status_code >= 500:     # busy: wait and retry
                    last = f"HTTP {r.status_code} from {model}"
                    time.sleep(min(float(r.headers.get("Retry-After", 2 * (attempt + 1))), 15))
                    continue
                if r.status_code != 200:
                    last = f"HTTP {r.status_code} from {model}: {r.text[:200]}"
                    break                                          # not retryable: try the next model
                choice = r.json()["choices"][0]
                content = (choice["message"].get("content") or "").strip()
                if not content:
                    last = f"{model} returned no answer (finish_reason={choice.get('finish_reason')})"
                    break
                self.last_model = model
                return SimpleNamespace(content=content)
        raise ModelError(last)


# ---------------------------------------------------------------------------
# Cloud model (Amazon Bedrock, Converse API)
# ---------------------------------------------------------------------------
# Bedrock errors worth waiting for and trying again; anything else moves on to the next model.
_BEDROCK_BUSY = {"ThrottlingException", "ServiceUnavailableException", "ModelNotReadyException",
                 "InternalServerException", "ModelTimeoutException", "TooManyRequestsException"}


class BedrockChat:
    """The same interface as NvidiaChat, for Amazon Bedrock: .invoke(messages) -> object with .content.

    Sign-in, in the order boto3 looks for it: AWS_BEARER_TOKEN_BEDROCK (a Bedrock API key, the simplest),
    or AWS_ACCESS_KEY_ID + AWS_SECRET_ACCESS_KEY, or an AWS CLI profile (AWS_PROFILE). Put them in .env.
    The Converse API is the same for every Bedrock model, so any model id from the console works in config.yaml."""

    def __init__(self) -> None:
        self.region = (os.environ.get("AWS_REGION") or cfg("model", "bedrock", "region", default="us-east-1")).strip()
        self.models = [m for m in [cfg("model", "bedrock", "name"), cfg("model", "bedrock", "fallback_name")] if m]
        self.max_tokens = int(cfg("model", "bedrock", "max_tokens", default=4096))
        self.temperature = cfg("model", "bedrock", "temperature", default=0)
        self.timeout = int(cfg("model", "request_timeout_seconds", default=180))
        self.last_model = ""
        self._client = None

    def client(self):
        if self._client is None:
            try:
                import boto3
                from botocore.config import Config
            except ImportError as e:
                raise ModelError("Amazon Bedrock needs boto3: run .venv\\Scripts\\pip install \"boto3>=1.39\"") from e
            self._client = boto3.client("bedrock-runtime", region_name=self.region, config=Config(
                read_timeout=self.timeout, connect_timeout=15, retries={"max_attempts": 1}))
        return self._client

    @staticmethod
    def _to_converse(messages) -> tuple[list[dict], list[dict]]:
        """LangChain messages -> (system blocks, alternating user/assistant messages). Secrets are removed first."""
        system, out = [], []
        for m in messages:
            text, _ = redact(str(m.content))            # secrets never leave this machine
            if m.type == "system":
                system.append({"text": text})
                continue
            role = "assistant" if m.type == "ai" else "user"
            if out and out[-1]["role"] == role:           # Bedrock wants user and assistant turns to alternate
                out[-1]["content"].append({"text": text})
            else:
                out.append({"role": role, "content": [{"text": text}]})
        return system, out

    def converse(self, system: list[dict], msgs: list[dict], model: str | None = None,
                 max_tokens: int | None = None, timeout_hint: str = ""):
        """One Converse call, trying `model` first and then the configured models. Returns .content (the text)."""
        try:
            from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
        except ImportError as e:
            raise ModelError("Amazon Bedrock needs boto3: run .venv\\Scripts\\pip install \"boto3>=1.39\"") from e
        settings = {"maxTokens": int(max_tokens or self.max_tokens)}
        if self.temperature is not None:
            settings["temperature"] = float(self.temperature)
        last = "no Bedrock model configured (model.bedrock.name in config.yaml)"
        for name in ([model] if model else []) + [m for m in self.models if m != model]:
            for attempt in range(4):
                try:
                    reply = self.client().converse(modelId=name, messages=msgs, inferenceConfig=settings,
                                                   **({"system": system} if system else {}))
                except NoCredentialsError as e:
                    raise ModelError("No AWS sign-in: set AWS_BEARER_TOKEN_BEDROCK (a Bedrock API key) in the .env "
                                     "file next to config.yaml") from e
                except ClientError as e:
                    code = e.response.get("Error", {}).get("Code", "")
                    msg = e.response.get("Error", {}).get("Message", "")[:200]
                    last = f"{code} from {name}: {msg}"
                    if code in _BEDROCK_BUSY:
                        time.sleep(min(2 * (attempt + 1), 15))
                        continue
                    break                                          # access denied, bad model id ...: next model
                except BotoCoreError as e:                         # network trouble: wait and retry
                    last = f"{type(e).__name__}: {str(e)[:150]}"
                    time.sleep(1 + attempt)
                    continue
                blocks = (reply.get("output", {}).get("message", {}) or {}).get("content", []) or []
                content = "\n".join(b["text"] for b in blocks if b.get("text")).strip()
                if not content:
                    last = f"{name} returned no answer (stopReason={reply.get('stopReason')})"
                    break
                self.last_model = name
                return SimpleNamespace(content=content)
        raise ModelError(last)

    def invoke(self, messages, model: str | None = None):
        system, msgs = self._to_converse(messages)
        return self.converse(system, msgs, model=model)


_CLOUD = ("nvidia", "bedrock")


@lru_cache(maxsize=2)
def _cloud_client(name: str):
    return BedrockChat() if name == "bedrock" else NvidiaChat()


def get_cloud():
    """The cloud client of the active provider (NVIDIA unless model.provider is "bedrock")."""
    return _cloud_client("bedrock" if provider() == "bedrock" else "nvidia")


def provider() -> str:
    return str(cfg("model", "provider", default="ollama")).lower()


def _fallback_to_ollama() -> bool:
    return bool(cfg("model", provider(), "fallback_to_ollama", default=True))


def fast_model() -> str | None:
    """The quick (and picture-reading) model for the screen guide's steps, for the active provider."""
    if provider() == "bedrock":
        return cfg("model", "bedrock", "fast_name", default=None) or None
    if provider() == "nvidia":
        return cfg("guide", "model", default=None) or None
    return None


def describe_model() -> str:
    if provider() == "nvidia":
        return f"{cfg('model', 'nvidia', 'name')} (NVIDIA cloud)"
    if provider() == "bedrock":
        return f"{cfg('model', 'bedrock', 'name')} (Amazon Bedrock, {get_cloud().region})"
    return f"{cfg('model', 'name')} (local Ollama)"


def ask_image(system: str, text: str, jpeg: bytes, model: str | None = None, max_tokens: int = 800,
              timeout: int = 40) -> str:
    """One call with a picture (a JPEG) and a question; returns the model's text. Cloud providers only."""
    import base64
    cloud = get_cloud()
    text, _ = redact(text)
    if provider() == "bedrock":
        msgs = [{"role": "user", "content": [{"text": text}, {"image": {"format": "jpeg", "source": {"bytes": jpeg}}}]}]
        return cloud.converse([{"text": system}], msgs, model=model or fast_model(), max_tokens=max_tokens).content
    uri = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()
    r = requests.post(f"{cloud.base_url}/chat/completions", headers=cloud._headers(), timeout=timeout, json={
        "model": model or fast_model() or cloud.models[0], "max_tokens": max_tokens, "temperature": 0,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": [{"type": "text", "text": text},
                                                  {"type": "image_url", "image_url": {"url": uri}}]}]})
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"]


def _invoke(messages, model: str | None = None):
    """One model call through the active provider, with the optional local fallback for cloud failures.
    model: a preferred cloud model for this call (ignored for the local provider)."""
    primary = get_llm()
    cloud = provider() in _CLOUD
    try:
        return primary.invoke(messages, model=model) if (model and cloud) else primary.invoke(messages)
    except ModelError as e:                                  # the cloud client reports its failures this way
        if not cloud or not _fallback_to_ollama():
            raise ModelError(f"Could not reach the cloud model ({e})") from e
        cloud_error = str(e)
    except Exception as e:
        if cloud:
            raise ModelError(f"The model call failed ({type(e).__name__}: {str(e)[:200]})") from e
        raise ModelError(
            f"Could not reach the local model '{cfg('model', 'name')}' at "
            f"{cfg('model', 'base_url')} ({type(e).__name__}: {str(e)[:200]})"
        ) from e
    try:
        return get_ollama().invoke(messages)
    except Exception as e:
        raise ModelError(f"Cloud model failed ({cloud_error}) and the local model is not available "
                         f"({type(e).__name__}: {str(e)[:120]})") from e


def get_llm():
    """Back-compat: the active chat object (cloud client or Ollama)."""
    return get_cloud() if provider() in _CLOUD else get_ollama()


def _parse(text: str) -> dict:
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.DOTALL).strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if not match:
            raise ValueError("reply was not JSON")
        data = json.loads(match.group(0))
    if not isinstance(data, dict):
        raise ValueError("reply was not a JSON object")
    return data


def ask_json(system: str, user: str, validate: Callable[[dict], dict], model: str | None = None) -> dict:
    """One model call that must return a JSON object accepted by `validate`.

    `validate` returns the cleaned dict or raises ValueError. A malformed reply is
    retried up to `malformed_output_retries` times, then ModelError is raised.
    """
    retries = int(cfg("limits", "malformed_output_retries", default=2))
    messages = [SystemMessage(system), HumanMessage(user)]
    last_problem = ""
    for attempt in range(retries + 1):
        reply = _invoke(messages, model)
        try:
            return validate(_parse(reply.content))
        except (ValueError, KeyError, TypeError) as e:
            last_problem = str(e)
            messages = [SystemMessage(system), HumanMessage(
                f"{user}\n\nYour previous reply was rejected: {last_problem}. "
                "Reply again with one valid JSON object only."
            )]
    raise MalformedOutput(
        f"The model returned a malformed answer {retries + 1} times in a row ({last_problem})."
    )
