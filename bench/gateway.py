"""Metering gateway: forwards chat completions, prices each one, and keeps every word of it.

It sits outside the system under test and prices each call from the provider's own `usage`, so no
cost figure in this repo is self-reported. The case id and attempt come from the URL path
(/c/<case>/<attempt>/v1), which works for the unmodified shipped agent and keeps parallel cases
apart. Two files are written as calls happen:

  ledger_all.jsonl  one row per call, discarded attempts included
  calls.jsonl       the full request body and the raw reply (synthetic data; never any headers)

A call whose cost cannot be known (timeout, dropped connection, 5xx, no usage) is recorded as
null, never as zero. The runner then discards that attempt and runs the case again.

A rate limit (429) also spoils the attempt: nothing more is forwarded for it, and the runner waits
and starts the case afresh. Any other refusal (quota, 401, 403, other 4xx) stops the whole run,
because waiting cannot fix it and scoring it would blame the agent for the provider's answer.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import threading
import time
import urllib.parse
from collections import defaultdict
from email.utils import parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

UPSTREAM_TIMEOUT_S = 90


def segment_chars(messages: list[dict], form: dict | None = None) -> dict[str, int]:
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
    if form:
        out["output_form"] = len(json.dumps(form, separators=(",", ":")))
    return dict(out)


ABANDONED = 400, b'{"error":"gateway: this attempt is being discarded"}'  # a status no client retries


def redact(reply: bytes, api_key: str) -> bytes:
    """Providers quote part of a bad key back in their error. Keep it out of files and output."""
    if api_key:
        reply = reply.replace(api_key.encode(), b"[key]")
    return re.sub(rb"\bsk-[\w*.-]{4,}", b"[key]", reply)


def wait_asked(headers) -> float | None:
    """Seconds from Retry-After, which may be a number or a date. None if absent or unreadable."""
    try:
        if headers.get("retry-after-ms"):
            return max(0.0, float(headers["retry-after-ms"]) / 1000)
        value = headers.get("Retry-After")
        if value is None:
            return None
        if re.fullmatch(r"\s*\d+(\.\d+)?\s*", value):
            return float(value)
        return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
    except (ValueError, TypeError):
        return None


def refusal(status: int, reply: bytes) -> str | None:
    """The provider's message if this is a refusal that waiting cannot fix, else None."""
    if not 400 <= status < 500:
        return None
    text = reply.decode("utf-8", "replace")
    try:
        error = json.loads(text)["error"]
        code, message = (error.get("code"), error.get("type")), error.get("message") or text
    except (ValueError, KeyError, TypeError, AttributeError):
        code, message = (), text
    if status == 429 and not {"insufficient_quota", "credit_balance_exhausted"} & set(map(str, code)):
        return None
    return f"the provider refused with HTTP {status}: {str(message)[:300]}"


def post(upstream: str, api_key: str, body: bytes) -> tuple[int, bytes, float | None, dict]:
    """Status, reply with any key removed, the wait the provider asked for, and where the time went.

    `first_byte_ms` runs from the request being sent to the first byte back. Replies are not
    streamed, so it holds the provider's queue and its generation together. Only one response
    header is kept, and never a request header.
    """
    url = urllib.parse.urlsplit(upstream.rstrip("/") + "/chat/completions")
    headers = {"Content-Type": "application/json", "User-Agent": "python"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    timing: dict = {"connect_ms": None, "first_byte_ms": None, "openai_processing_ms": None}
    kind = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    conn = kind(url.netloc, timeout=UPSTREAM_TIMEOUT_S)
    since = lambda start: round((time.perf_counter() - start) * 1000, 1)  # noqa: E731
    try:
        start = time.perf_counter()
        conn.connect()  # name lookup, TCP and TLS
        timing["connect_ms"] = since(start)
        conn.request("POST", url.path, body=body, headers=headers)
        start = time.perf_counter()
        resp = conn.getresponse()
        timing["first_byte_ms"] = since(start)
        try:
            timing["openai_processing_ms"] = float(resp.headers["openai-processing-ms"])
        except (TypeError, ValueError):
            pass
        reply = resp.read()
        if resp.status == 200:
            return 200, reply, None, timing
        return resp.status, redact(reply, api_key), wait_asked(resp.headers), timing
    except (OSError, http.client.HTTPException) as exc:  # refused, reset or timed out: the provider may still have charged
        return 504, json.dumps({"error": f"gateway: {type(exc).__name__}: {exc}"}).encode(), None, timing
    finally:
        conn.close()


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
    def __init__(self, out: Path, prices: dict, upstream: str, api_key: str = "",
                 limit: float = float("inf")) -> None:
        self.limit = limit  # stop forwarding once this run has cost more than this
        self.upstream, self.api_key, self.prices = upstream, api_key, prices
        self.changed = threading.Condition()
        self.rows: dict[tuple[str, str], list[dict]] = defaultdict(list)
        self.last_reply: dict[tuple[str, str], str] = {}
        self.open_calls: dict[tuple[str, str], int] = defaultdict(int)
        self.limited: dict[tuple[str, str], float | None] = {}  # attempt -> wait asked for
        self.stopped: str | None = None  # first reason to stop; nothing is forwarded after it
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
            if self.stopped or key in self.limited:
                return ABANDONED
            self.open_calls[key] += 1
        started = time.perf_counter()
        status, reply, wait = 504, b'{"error":"gateway: internal error"}', None
        timing: dict = {}
        try:
            status, reply, wait, timing = post(self.upstream, self.api_key, body)
            return ABANDONED if 400 <= status < 500 else (status, reply)
        finally:
            request, text = json.loads(body), reply.decode("utf-8", "replace")
            row = {"case_id": case_id, "attempt": int(attempt), "stage": stage,
                   "requested_model": request.get("model"), "status": status, **meter(status, reply, self.prices),
                   "wall_ms": round((time.perf_counter() - started) * 1000), **timing,
                   "segment_chars": segment_chars(request.get("messages") or [], request.get("response_format"))}
            with self.changed:
                if final := refusal(status, reply):
                    self.stopped = self.stopped or final
                elif status == 429:
                    self.limited[key] = wait
                self.rows[key].append(row)
                row["call"] = len(self.rows[key])
                self.last_reply[key] = text
                self.spend += row["cost_usd"] or 0.0
                if self.spend > self.limit:
                    self.stopped = self.stopped or (f"this run cost ${self.spend:.4f}, over 1.5 times its estimate"
                                                    f" (limit ${self.limit:.4f})")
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

    def stop(self, reason: str) -> None:
        with self.changed:
            self.stopped = self.stopped or reason

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.ledger.close()
        self.calls.close()


def load_prices(path: Path) -> dict:
    return {k: v for k, v in json.loads(path.read_text()).items() if not k.startswith("_")}


def upstream_from_env() -> tuple[str, str]:
    return os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1"), os.environ.get("LLM_API_KEY", "")
