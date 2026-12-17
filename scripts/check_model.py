"""Check a chat model: send one short prompt and print the reply, the model that answered and the time taken.

    .venv\\Scripts\\python.exe scripts\\check_model.py            # the provider set in config.yaml (model.provider)
    .venv\\Scripts\\python.exe scripts\\check_model.py bedrock    # Amazon Bedrock, whatever config.yaml says
    .venv\\Scripts\\python.exe scripts\\check_model.py nvidia
    .venv\\Scripts\\python.exe scripts\\check_model.py ollama
    .venv\\Scripts\\python.exe scripts\\check_model.py bedrock --fast   # the screen guide's fast model instead

Nothing is changed. Secrets are never printed: only whether a key is set.
"""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langchain_core.messages import HumanMessage, SystemMessage  # noqa: E402

from agent import llm  # noqa: E402
from appconfig import cfg  # noqa: E402

PROMPT = [SystemMessage("You are a helpful IT assistant. Reply with one short sentence."),
          HumanMessage("Say hello and name the model you are.")]


def main() -> int:
    args = [a.lower() for a in sys.argv[1:]]
    name = next((a for a in args if a in ("bedrock", "nvidia", "ollama")), llm.provider())
    fast = "--fast" in args
    print(f"Provider: {name}")
    if name == "bedrock":
        signed = ("Bedrock API key" if os.environ.get("AWS_BEARER_TOKEN_BEDROCK") else
                  "AWS access key" if os.environ.get("AWS_ACCESS_KEY_ID") else
                  f"AWS profile {os.environ['AWS_PROFILE']}" if os.environ.get("AWS_PROFILE") else "NOT SET")
        client = llm.BedrockChat()
        model = cfg("model", "bedrock", "fast_name") if fast else None
        print(f"Sign-in: {signed}\nRegion: {client.region}\nModels: {model or ', '.join(client.models)}")
    elif name == "nvidia":
        client = llm.NvidiaChat()
        model = cfg("guide", "model") if fast else None
        print(f"Key {client.key_env}: {'set' if os.environ.get(client.key_env) else 'NOT SET'}\n"
              f"Models: {model or ', '.join(client.models)}")
    else:
        client, model = llm.get_ollama(), None
        print(f"Model: {cfg('model', 'name')} at {cfg('model', 'base_url')}")
    start = time.monotonic()
    try:
        reply = client.invoke(PROMPT, model=model) if model else client.invoke(PROMPT)
    except Exception as e:
        print(f"FAILED: {type(e).__name__}: {str(e)[:400]}")
        return 1
    answered = getattr(client, "last_model", "") or cfg("model", "name")
    print(f"Answered by: {answered}\nReply: {str(reply.content).strip()[:300]}\n"
          f"Time: {time.monotonic() - start:.1f}s\nOK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
