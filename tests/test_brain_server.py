import pytest

pytest.importorskip("brain.graph")
pytest.importorskip("brain.text")

from brain import server  # noqa: E402
from brain.contract import Refused  # noqa: E402


def test_long_answers_say_they_are_cut():
    whole = {"status": "ok", "rows": [{"name": "x" * 900}] * 100, "total": 100}
    cut = server.fit(whole, "rows")
    assert 0 < cut["shown"] == len(cut["rows"]) < 100 and cut["total"] == 100
    assert server.fit({"rows": [1]}, "rows") == {"rows": [1]}


def test_no_caller_and_a_broken_source_give_a_fixed_code_only(monkeypatch):
    with pytest.raises(Refused, match="NOT_ALLOWED"):
        server.run("brain_map", {}, {"host": object()})

    def broken(*_):
        raise RuntimeError("Made-up Person")

    monkeypatch.setattr(server.graph, "brain_map", broken)
    with pytest.raises(Refused) as caught:
        server.run("brain_map", {"_client": "made-up"}, {"host": object()})
    assert str(caught.value) == "SOURCE_UNAVAILABLE"
