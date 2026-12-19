"""OpenAI-compatible client for the Modal vLLM endpoint."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass

MODEL = "qwen-coder"  # --served-model-name in modal_app.py
# Qwen3-Coder recommended sampling, with temperature lowered for edit precision.
SAMPLING = {"temperature": 0.3, "top_p": 0.8}
EXTRA = {"top_k": 20, "repetition_penalty": 1.05}


class ConfigError(RuntimeError):
    pass


@dataclass
class Usage:
    prompt: int = 0
    cached: int = 0
    completion: int = 0
    calls: int = 0
    seconds: float = 0.0
    truncated: bool = False


class QwenClient:
    def __init__(self, url: str | None = None, key: str | None = None, timeout: float = 900):
        url = url or os.environ.get("QWEN_BRIDGE_URL")
        key = key or os.environ.get("QWEN_BRIDGE_KEY")
        if not url or not key:
            raise ConfigError("set QWEN_BRIDGE_URL (Modal endpoint ending in /v1) and QWEN_BRIDGE_KEY")
        url = url.rstrip("/")
        if not url.endswith("/v1"):
            url += "/v1"
        from openai import OpenAI  # imported lazily so tests don't need network config

        # max_retries covers 5xx/429/timeouts with backoff, which absorbs Modal cold starts.
        self._c = OpenAI(base_url=url, api_key=key, timeout=timeout, max_retries=4)
        self.usage = Usage()

    def chat(self, messages: list[dict], max_tokens: int, json_schema: dict | None = None) -> str:
        kwargs = {}
        if json_schema is not None:
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "result", "schema": json_schema, "strict": True},
            }
        t0 = time.monotonic()
        r = self._c.chat.completions.create(
            model=MODEL, messages=messages, max_tokens=max_tokens, extra_body=EXTRA, **SAMPLING, **kwargs,
        )
        self.usage.seconds += time.monotonic() - t0
        self.usage.calls += 1
        if r.usage:
            self.usage.prompt += r.usage.prompt_tokens or 0
            self.usage.completion += r.usage.completion_tokens or 0
            details = getattr(r.usage, "prompt_tokens_details", None)
            self.usage.cached += (getattr(details, "cached_tokens", 0) or 0) if details else 0
        choice = r.choices[0]
        if choice.finish_reason == "length":
            self.usage.truncated = True
        return choice.message.content or ""

    def warm(self) -> list[str]:
        return [m.id for m in self._c.models.list().data]
