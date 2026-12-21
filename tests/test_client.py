import http.client
import io
import json
import urllib.request

import pytest
from harbour import llm as shipped
from lean import llm

GOOD = {"model": "m", "choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}


@pytest.mark.parametrize("error", [ConnectionResetError("reset"), http.client.RemoteDisconnected("gone"), TimeoutError()])
def test_a_dropped_connection_is_retried_then_reported_cleanly(monkeypatch, error):
    monkeypatch.setattr(shipped, "_sleep_backoff", lambda attempt: None)
    replies = [error, io.BytesIO(json.dumps(GOOD).encode())]

    def urlopen(*args, **kwargs):
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    call = dict(model="m", effort="none", max_tokens=5, stage="s")
    assert llm.complete([], **call)["content"] == "ok"
    replies[:] = [error] * 4
    with pytest.raises(llm.LLMError):
        llm.complete([], **call)
