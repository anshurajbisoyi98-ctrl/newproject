"""Empty model replies, and two evaluator rules that could be skipped."""
import io
import json
import sys
from fractions import Fraction
from pathlib import Path

import pytest

CODE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(CODE), str(CODE / "evaluation")]
import checks  # noqa: E402
from agent import llm  # noqa: E402


@pytest.mark.parametrize("content", [None, "null", "[]"])
def test_an_empty_reply_is_a_model_error(monkeypatch, tmp_path, content):
    monkeypatch.setenv("GROQ_API_KEY", "test")
    reply = {"choices": [{"message": {"content": content}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}
    monkeypatch.setattr(llm.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(json.dumps(reply).encode()))
    client = llm.Client()
    monkeypatch.setattr(client, "cache", tmp_path)
    monkeypatch.setattr(client, "_pace", lambda *a: None)
    client.roles["judge"] = [("groq", "test-model")]
    with pytest.raises(llm.ModelError):
        client.json("judge", "s", "u", {"type": "object"})


def checker(monkeypatch, fundable):
    """One ad whose open rate is inside the limit even in the worst case."""
    c = checks._Checker.__new__(checks._Checker)
    pair = {"ad_cap": None, "outcome_status": "confirmed", "rate_status": "pending", "meets_limit": None,
            "outcomes": 5, "rate": None, "limit": None}
    c.found, c.rules, c.terms, c.case_id = [], {}, {}, "case_x"
    c.request = {"secondary_metric": "rate"}
    c.pairs = {("ad", "scope"): pair}
    c.data = type("D", (), {"ads": {"ad": {"ad_source": "client"}},
                            "scopes": {"scope": {"case_id": "case_x", "eligible": 1}}})()
    seen = []
    c.add = lambda layer, code, detail="": seen.append(code)
    monkeypatch.setattr(checks, "worst_case_passes", lambda *a: True)
    monkeypatch.setattr(checks, "fundable", lambda *a: fundable)
    c.one_allocation(("ad", "scope"), Fraction(50))
    return seen


def test_worst_case_spend_still_meets_the_other_rules(monkeypatch):
    assert checker(monkeypatch, True) == []
    assert checker(monkeypatch, False) == ["not_fundable"]
