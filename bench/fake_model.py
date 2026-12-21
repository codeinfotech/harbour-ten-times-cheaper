"""A stand-in provider for testing the runner. It is not a model and its results mean nothing.

Every reply's token counts are a fingerprint of the customer message in that request. So a test can
work out what each case must cost without asking the gateway, and a cost that lands on the wrong
case shows up at once.
"""
from __future__ import annotations

import json
import random
import threading
import time
import zlib
from collections import Counter
from http.server import BaseHTTPRequestHandler

import lean  # noqa: F401
from bench.gateway import _Server
from harbour import llm as shipped
from lean import rules
from lean.fullplan import PLAN_PROMPT, _INTENT

_TOOL = {v: k for k, v in _INTENT.items()}


def fingerprint(message: str) -> tuple[int, int]:
    code = zlib.crc32(message.strip().encode())
    return 1000 + code % 100_003, 10 + code % 997


def customer_message(messages: list[dict]) -> str:
    return messages[1]["content"].split("essage:\n", 1)[1]


def answer(messages: list[dict]) -> str:
    system = messages[0]["content"]
    if system.startswith("You are Harbour"):
        return shipped._fake_completion(messages, max_tokens=800, tools=None)["content"]
    reading = rules.read(customer_message(messages))
    if system != PLAN_PROMPT:
        return reading.as_json()
    steps = []
    for req in reading.requests:
        tool = _TOOL.get(req["intent"])
        kinds = req.pop("kinds", [])
        base = {"tool": tool, **req} if tool else {"tool": "hand_off", "quote": req.get("quote"),
                "reason": req["intent"] if req["intent"] == "move_payment" else "out_of_scope"}
        steps += [{**base, "kind": k} for k in kinds] or [base]
    return json.dumps({"steps": steps, "last4": reading.last4})


class FakeModel:
    """`faults` maps a customer message to what its first call does: "500", "hang_up" or "no_usage"."""

    def __init__(self, faults: dict[str, str] | None = None, returned_model: str | None = None) -> None:
        self.faults, self.returned_model = dict(faults or {}), returned_model
        self.lock, self.calls, self.busy, self.peak = threading.Lock(), Counter(), 0, 0
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args) -> None:
                pass

            def do_POST(self) -> None:  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                messages = body["messages"]
                message = customer_message(messages) if len(messages) > 1 else ""
                with fake.lock:
                    fake.calls[message] += 1
                    fake.busy += 1
                    fake.peak = max(fake.peak, fake.busy)
                    fault = fake.faults.pop(message, None)
                time.sleep(random.uniform(0.005, 0.04))  # so parallel cases really interleave
                with fake.lock:
                    fake.busy -= 1
                if fault == "hang_up":
                    self.close_connection = True
                    self.connection.close()
                    return
                tokens_in, tokens_out = fingerprint(message)
                reply = {"model": fake.returned_model or body["model"],
                         "choices": [{"message": {"content": answer(messages) if message else "ok"}, "finish_reason": "stop"}],
                         "usage": {"prompt_tokens": tokens_in, "completion_tokens": tokens_out}}
                if fault == "no_usage":
                    del reply["usage"]
                data = json.dumps(reply).encode()
                self.send_response(500 if fault == "500" else 200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = _Server(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def __enter__(self) -> "FakeModel":
        return self

    def __exit__(self, *exc) -> None:
        self.server.shutdown()
        self.server.server_close()
