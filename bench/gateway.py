"""Metering gateway: forwards chat completions, prices each one, and keeps every word of it.

It sits outside the system under test and prices each call from the provider's own `usage`, so no
cost figure in this repo is self-reported. The case id and attempt come from the URL path
(/c/<case>/<attempt>/v1), which works for the unmodified shipped agent and keeps parallel cases
apart. Two files are written as calls happen:

  ledger_all.jsonl  one row per call, discarded attempts included
  calls.jsonl       the full request body and the raw reply (synthetic data; never any headers)

A call whose cost cannot be known (timeout, dropped connection, 5xx, no usage) is recorded as
null, never as zero. The runner then discards that attempt and runs the case again.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

UPSTREAM_TIMEOUT_S = 90


def segment_chars(messages: list[dict]) -> dict[str, int]:
    """Characters per prompt segment, used to allocate a call's metered input tokens."""
    out: dict[str, int] = defaultdict(int)
    for i, m in enumerate(messages):
        text = str(m.get("content") or "")
        if m.get("role") == "system":
            out["instructions"] += len(text)
        elif text.startswith("Previous attempt transcript:"):
            out["carried_retry"] += len(text)
        elif i == 1:
            out["customer_message"] += len(text)
        else:
            out["turn_history"] += len(text)
    return dict(out)


def post(upstream: str, api_key: str, body: bytes) -> tuple[int, bytes]:
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(upstream.rstrip("/") + "/chat/completions", data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=UPSTREAM_TIMEOUT_S) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (OSError, http.client.HTTPException) as exc:  # refused, reset or timed out: the provider may still have charged
        return 504, json.dumps({"error": f"gateway: {type(exc).__name__}: {exc}"}).encode()


def meter(status: int, reply: bytes, prices: dict) -> dict:
    """Tokens and cost of one reply. All null when the cost cannot be known."""
    unknown = {"model": None, "input_tokens": None, "output_tokens": None, "reasoning_tokens": None,
               "cached_input_tokens": None, "cost_usd": None}
    if 400 <= status < 500:  # rejected before any generation, so nothing was charged
        return {**unknown, "input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0,
                "cached_input_tokens": 0, "cost_usd": 0.0}
    if status != 200:
        return unknown
    try:
        data = json.loads(reply)
        usage, model = data["usage"], data["model"]
        tokens_in, tokens_out = int(usage["prompt_tokens"]), int(usage["completion_tokens"])
    except (ValueError, KeyError, TypeError):
        return unknown
    price = prices.get(model)
    return {"model": model, "input_tokens": tokens_in, "output_tokens": tokens_out,
            "reasoning_tokens": (usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0,
            "cached_input_tokens": (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0,
            "cost_usd": (tokens_in * price["input"] + tokens_out * price["output"]) / 1e6 if price else None}


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 256  # the default of 5 resets connections when cases start together


class Gateway:
    def __init__(self, out: Path, prices: dict, upstream: str, api_key: str = "") -> None:
        self.upstream, self.api_key, self.prices = upstream, api_key, prices
        self.changed = threading.Condition()
        self.rows: dict[tuple[str, str], list[dict]] = defaultdict(list)
        self.last_reply: dict[tuple[str, str], str] = {}
        self.open_calls: dict[tuple[str, str], int] = defaultdict(int)
        self.spend = 0.0
        self.ledger = (out / "ledger_all.jsonl").open("w", encoding="utf-8")
        self.calls = (out / "calls.jsonl").open("w", encoding="utf-8")
        gateway = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args) -> None:
                pass

            def do_POST(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                match = re.fullmatch(r"/c/([\w.-]+)/(\d+)/v1/chat/completions", self.path)
                status, reply = gateway.forward(
                    match.group(1), match.group(2), self.headers.get("X-Harbour-Stage", "agent_loop"),
                    body) if match else (404, b'{"error":"unknown path"}')
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(reply)))
                    self.end_headers()
                    self.wfile.write(reply)
                except OSError:
                    pass  # the agent gave up waiting; the call is still on the ledger

        self.server = _Server(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def url(self, case_id: str, attempt: int) -> str:
        return f"http://127.0.0.1:{self.port}/c/{case_id}/{attempt}/v1"

    def forward(self, case_id: str, attempt: str, stage: str, body: bytes) -> tuple[int, bytes]:
        key = (case_id, attempt)
        with self.changed:
            self.open_calls[key] += 1
        started = time.perf_counter()
        status, reply = 504, b'{"error":"gateway: internal error"}'
        try:
            status, reply = post(self.upstream, self.api_key, body)
            return status, reply
        finally:
            request, text = json.loads(body), reply.decode("utf-8", "replace")
            row = {"case_id": case_id, "attempt": int(attempt), "stage": stage,
                   "requested_model": request.get("model"), "status": status, **meter(status, reply, self.prices),
                   "wall_ms": round((time.perf_counter() - started) * 1000),
                   "segment_chars": segment_chars(request.get("messages") or [])}
            with self.changed:
                self.rows[key].append(row)
                row["call"] = len(self.rows[key])
                self.last_reply[key] = text
                self.spend += row["cost_usd"] or 0.0
                self.ledger.write(json.dumps(row) + "\n")
                self.calls.write(json.dumps({"case_id": case_id, "attempt": int(attempt), "call": row["call"],
                                             "stage": stage, "status": status, "request": request,
                                             "raw_reply": text}, ensure_ascii=False) + "\n")
                self.ledger.flush()
                self.calls.flush()
                self.open_calls[key] -= 1
                self.changed.notify_all()

    def settle(self, case_id: str, attempt: int) -> list[dict]:
        """This attempt's rows, once no call is still in flight (an agent may have timed out)."""
        key = (case_id, str(attempt))
        with self.changed:
            self.changed.wait_for(lambda: not self.open_calls[key], timeout=UPSTREAM_TIMEOUT_S + 10)
            if self.open_calls[key]:
                raise RuntimeError(f"{case_id}: a call never finished, so its cost is unknown")
            return list(self.rows[key])

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.ledger.close()
        self.calls.close()


def load_prices(path: Path) -> dict:
    return {k: v for k, v in json.loads(path.read_text()).items() if not k.startswith("_")}


def upstream_from_env() -> tuple[str, str]:
    return os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1"), os.environ.get("LLM_API_KEY", "")
