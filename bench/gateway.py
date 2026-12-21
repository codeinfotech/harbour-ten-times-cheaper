"""Metering gateway: forwards chat completions and writes one ledger row per call.

It sits outside the system under test and prices each call from the provider's own `usage`, so no
cost figure in this repo is self-reported. The case id comes from the URL path (/c/<case>/v1),
which works for the unmodified shipped agent. Prompts and replies are never written to disk.
"""
from __future__ import annotations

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


class UnpricedModel(RuntimeError):
    pass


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


class Gateway:
    def __init__(self, ledger: Path, prices: dict, upstream: str, api_key: str = "") -> None:
        self.upstream, self.api_key, self.prices = upstream.rstrip("/"), api_key, prices
        self.lock, self.seq = threading.Lock(), defaultdict(int)
        self.unpriced: set[str] = set()
        self.file = ledger.open("w", encoding="utf-8")
        gateway = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args) -> None:
                pass

            def do_POST(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                match = re.fullmatch(r"/c/([\w.-]+)/v1/chat/completions", self.path)
                if match:
                    status, reply = gateway.forward(
                        match.group(1), self.headers.get("X-Harbour-Stage", "agent_loop"), body)
                else:
                    status, reply = 404, b'{"error":"unknown path"}'
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def url(self, case_id: str) -> str:
        return f"http://127.0.0.1:{self.port}/c/{case_id}/v1"

    def forward(self, case_id: str, stage: str, body: bytes) -> tuple[int, bytes]:
        started = time.perf_counter()
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        try:
            req = urllib.request.Request(self.upstream + "/chat/completions", data=body,
                                         headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=90) as resp:
                status, reply = resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            status, reply = exc.code, exc.read()
        except (urllib.error.URLError, TimeoutError) as exc:
            status, reply = 502, json.dumps({"error": str(exc)}).encode()

        request = json.loads(body)
        row = {"case_id": case_id, "stage": stage, "requested_model": request.get("model"),
               "model": None, "status": status, "input_tokens": 0, "output_tokens": 0,
               "reasoning_tokens": 0, "cached_input_tokens": 0, "cost_usd": 0.0,
               "wall_ms": round((time.perf_counter() - started) * 1000),
               "segment_chars": segment_chars(request.get("messages") or [])}
        if status == 200:
            data = json.loads(reply)
            usage, model = data.get("usage") or {}, data.get("model")
            price = self.prices.get(model)
            if price is None or "prompt_tokens" not in usage:
                self.unpriced.add(str(model))
            else:
                row.update(
                    model=model, input_tokens=usage["prompt_tokens"],
                    output_tokens=usage["completion_tokens"],
                    reasoning_tokens=(usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0,
                    cached_input_tokens=(usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0,
                    cost_usd=(usage["prompt_tokens"] * price["input"]
                              + usage["completion_tokens"] * price["output"]) / 1e6)
        self.write(row)
        return status, reply

    def write(self, row: dict) -> None:
        with self.lock:
            self.seq[row["case_id"]] += 1
            row["call"] = self.seq[row["case_id"]]
            self.file.write(json.dumps(row) + "\n")
            self.file.flush()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.file.close()
        if self.unpriced:
            raise UnpricedModel(f"no verified price for {sorted(self.unpriced)}; add it to bench/prices.json")


def load_prices(path: Path) -> dict:
    return {k: v for k, v in json.loads(path.read_text()).items() if not k.startswith("_")}


def upstream_from_env() -> tuple[str, str]:
    return os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1"), os.environ.get("LLM_API_KEY", "")
