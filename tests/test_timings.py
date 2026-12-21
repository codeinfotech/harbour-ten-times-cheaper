"""Where the waiting time goes is saved for every call, and nothing else from the headers is."""
import gzip

import pytest
from bench import run
from bench.fake_model import FakeModel
from test_runner import CASES, POINTS, PRICES, lines, measure

FIELDS = ("connect_ms", "first_byte_ms", "openai_processing_ms")


@pytest.mark.parametrize("header,want", [("123", 123.0), (None, None), ("junk", None)])
def test_every_call_records_its_timings(tmp_path, header, want):
    with FakeModel(processing_ms=header) as fake:
        _, out = measure(tmp_path, "P5", CASES[:6], fake)
    rows = [r for r in lines(out / "ledger_all.jsonl")]
    assert rows
    for r in rows:
        assert r["openai_processing_ms"] == want
        assert r["connect_ms"] >= 0 and r["first_byte_ms"] >= 4  # the stand-in sleeps at least 5 ms
        assert r["connect_ms"] + r["first_byte_ms"] <= r["wall_ms"] + 2


def test_a_dropped_connection_still_has_a_row_with_blanks(tmp_path):
    with FakeModel(faults={CASES[0]["message"]: "hang_up"}) as fake:
        _, out = measure(tmp_path, "P5", CASES[:1], fake)
    first, second = lines(out / "ledger_all.jsonl")[:2]
    assert first["status"] == 504 and first["connect_ms"] >= 0 and first["first_byte_ms"] is None
    assert second["first_byte_ms"] is not None


def test_no_key_or_header_is_saved(tmp_path):
    with FakeModel(processing_ms="9") as fake:
        out = tmp_path / "run"
        run.run_point(POINTS["P5"], CASES[:2], run.CASE_FILES["public"], out, jobs=1, upstream=(fake.url, "sk-secret-key"),
                      prices=PRICES, budget=1e9, meta={})
    for path in out.iterdir():
        data = (gzip.open(path).read() if path.suffix == ".gz" else path.read_bytes()).lower()
        for word in (b"sk-secret", b"bearer", b"authorization", b"user-agent", b"x-other", b"not-for-saving"):
            assert word not in data, (path.name, word)
