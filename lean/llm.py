"""Outbound model call. Same LLM_* environment and wire quirks as harbour/llm.py.

Separate from the shipped client for two reasons only: the model is chosen per call (primary or
fallback), and `reasoning_effort` must be sent or a reasoning model bills hidden output tokens.
"""
from __future__ import annotations

import http.client
import json
import os
import urllib.error
import urllib.request

from . import ROOT  # noqa: F401 - puts harbour on sys.path
from harbour import llm as shipped
from harbour import tracing

LLMError = shipped.LLMError


def complete(messages: list[dict], *, model: str, effort: str, max_tokens: int, stage: str,
             response_format: dict | None = None) -> dict:
    base = os.environ.get("LLM_BASE_URL", shipped.DEFAULT_BASE_URL).rstrip("/")
    payload = {"model": model, "messages": messages, "max_completion_tokens": max_tokens}
    if effort:
        payload["reasoning_effort"] = effort
    if response_format:
        payload["response_format"] = response_format
    headers = {"Content-Type": "application/json", "X-Harbour-Stage": stage}
    if os.environ.get("LLM_API_KEY"):
        headers["Authorization"] = f"Bearer {os.environ['LLM_API_KEY']}"
    headers.update(shipped._extra_headers())
    body = json.dumps(payload).encode()
    timeout = float(os.environ.get("LLM_TIMEOUT", "60"))
    attempts = max(1, int(os.environ.get("LLM_MAX_RETRIES", "4")))

    with tracing.start_span(f"chat {model}", **{
        "gen_ai.system": "openai", "gen_ai.operation.name": "chat",
        "gen_ai.request.model": model, "gen_ai.request.max_tokens": max_tokens,
        "harbour.case_id": tracing.current_case_id(), "harbour.stage": stage,
    }) as span:
        for attempt in range(attempts):
            last = attempt == attempts - 1
            try:
                req = urllib.request.Request(f"{base}/chat/completions", data=body,
                                             headers=headers, method="POST")
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    raw = json.loads(resp.read().decode())
                result = shipped._normalise(raw, model)
                # The shipped client drops this field, and a refusal must not look like an empty reply.
                result["refusal"] = ((raw.get("choices") or [{}])[0].get("message") or {}).get("refusal")
                break
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:300]
                if last or exc.code not in shipped._RETRY_STATUS:
                    raise LLMError(f"HTTP {exc.code}: {detail}") from exc
            except (OSError, http.client.HTTPException, json.JSONDecodeError) as exc:
                if last:
                    raise LLMError(f"transport error: {exc}") from exc
            shipped._sleep_backoff(attempt)
        span.update(**{
            "gen_ai.usage.input_tokens": result["usage"]["input_tokens"],
            "gen_ai.usage.output_tokens": result["usage"]["output_tokens"],
            "gen_ai.response.model": result["model"],
        })
        return result
