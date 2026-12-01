import json
import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from os import getenv
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from dotenv import dotenv_values

logger = logging.getLogger(__name__)
THINK_BLOCK = re.compile(r"<think>.*?</think>", flags=re.I | re.S)


class LMStudioError(Exception):
    """A reportable LM Studio error without request or response contents."""


@contextmanager
def local_client(*, model: str | None = None, reasoning: bool | None = None) -> Iterator["LMStudioClient"]:
    settings = dotenv_values(Path(".env"), interpolate=False)
    base = settings.get("LMSTUDIO_BASE_URL") or getenv("LMSTUDIO_BASE_URL") or "http://localhost:1234"
    model = model or settings.get("LMSTUDIO_MODEL") or getenv("LMSTUDIO_MODEL")
    if not model:
        raise LMStudioError("Set LMSTUDIO_MODEL in .env to the local Qwen model ID.")
    try:
        url = urlsplit(base)
        valid = url.scheme in {"http", "https"} and url.hostname and url.username is None and not (url.query or url.fragment)
    except ValueError:
        valid = False
    if not valid:
        raise LMStudioError("Set LMSTUDIO_BASE_URL to the local server URL without credentials or query parameters.")
    with httpx.Client(trust_env=False) as http:
        yield LMStudioClient(http, base, model, reasoning=reasoning)


class LMStudioClient:
    def __init__(
        self, client: httpx.Client, base_url: str, model: str, *, reasoning: bool | None = None,
    ) -> None:
        self._client = client
        base = base_url.rstrip("/")
        self._url = base + ("/v1" if not urlsplit(base).path else "") + "/chat/completions"
        self._models_url = base.removesuffix("/v1") + "/api/v0/models"
        self._loaded_models_url = base.removesuffix("/v1") + "/api/v1/models"
        self.model = model
        self.reasoning = reasoning
        self.tokens_in = 0
        self.tokens_out = 0
        self.total_tokens_in = 0
        self.total_tokens_out = 0
        self.calls = 0
        self.last_chat_responses: list[str] = []

    def model_info(self) -> dict[str, str | int | None] | str:
        try:
            response = self._client.get(self._models_url, timeout=5, follow_redirects=False)
            if response.is_success:
                for model in response.json().get("data", []):
                    if model.get("id") == self.model and model.get("state") == "loaded":
                        maximum = model.get("max_context_length")
                        return {
                            "id": self.model,
                            "quantization": model.get("quantization"),
                            "context_length": model.get("loaded_context_length") or model.get("context_length") or maximum,
                            "max_context_length": maximum,
                        }
        except (httpx.HTTPError, AttributeError, TypeError, ValueError):
            pass
        return "unavailable"

    def loaded_model_info(self) -> dict[str, str | int | None]:
        try:
            response = self._client.get(self._loaded_models_url, timeout=5, follow_redirects=False)
            if response.is_success:
                for model in response.json()["models"]:
                    for instance in model["loaded_instances"]:
                        context = instance["config"].get("context_length")
                        if instance["id"] == self.model and type(context) is int and context > 0:
                            return {
                                "id": instance["id"], "context_length": context,
                                "model_key": model["key"],
                                "quantization": (model.get("quantization") or {}).get("name"),
                            }
        except (httpx.HTTPError, AttributeError, KeyError, TypeError, ValueError):
            pass
        raise LMStudioError("LM Studio did not report a loaded instance with the requested model ID and context length.")

    def chat_json(self, system: str, user: str, schema: dict[str, Any]) -> dict[str, Any]:
        self.tokens_in = self.tokens_out = 0
        self.last_chat_responses = []
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": 0,
            "chat_template_kwargs": {"enable_thinking": self.reasoning is True},
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "response", "strict": True, "schema": schema},
            },
        }
        if self.reasoning is not True:
            payload["reasoning_effort"] = "none"
        attempts = 2 if self.reasoning is None else 1
        for _ in range(attempts):
            response = self._request(payload)
            try:
                body = response.json()
                self._record_usage(body.get("usage"))
                content = body["choices"][0]["message"]["content"]
                if isinstance(content, str):
                    self.last_chat_responses.append(content)
                result = json.loads(THINK_BLOCK.sub("", content))
                if isinstance(result, dict):
                    return result
            except (AttributeError, IndexError, KeyError, TypeError, ValueError):
                continue
        message = "LM Studio returned invalid JSON"
        return {"error": message + (" after a retry." if attempts == 2 else ".")}

    def _request(self, payload: dict[str, Any]) -> httpx.Response:
        for _ in range(2):
            self.calls += 1
            try:
                response = self._client.post(self._url, json=payload, timeout=120, follow_redirects=False)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                continue
            except httpx.RequestError:
                break
            if not response.is_success:
                raise LMStudioError(f"LM Studio returned HTTP {response.status_code}. Check the server and model configuration.")
            return response
        raise LMStudioError("Could not reach LM Studio. Check that its local server is running.")

    def _record_usage(self, usage: object) -> None:
        if isinstance(usage, dict):
            tokens_in = usage.get("prompt_tokens", 0)
            tokens_out = usage.get("completion_tokens", 0)
            tokens_in = tokens_in if isinstance(tokens_in, int) and tokens_in >= 0 else 0
            tokens_out = tokens_out if isinstance(tokens_out, int) and tokens_out >= 0 else 0
            self.tokens_in += tokens_in
            self.tokens_out += tokens_out
            self.total_tokens_in += tokens_in
            self.total_tokens_out += tokens_out
            logger.info("LM Studio usage: %d tokens in, %d tokens out", tokens_in, tokens_out)
