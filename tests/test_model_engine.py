"""The language model engine, tested against a fake provider. No network, no key."""
import json

import httpx
import pytest

from app import document
from app.config import ROOT, load_config
from app.engines.llm import ModelEngine, ModelEngineError

SAMPLE = ROOT / "samples" / "invoices" / "inv01.pdf"
FAKE_KEY = "test-key-not-real-123"
ENTRY = {
    "supplier_name": "Bluegrain Office Supplies", "supplier_tax_id": "36BLGRN4821K1ZR", "invoice_number": "BOS/26-27/0412",
    "invoice_date": "2026-11-03", "due_date": "03/12/2026", "po_number": "PO-7781", "currency": "INR",
    "line_items": [{"description": "A4 copier paper", "code": "4802", "quantity": 40, "rate": 245, "amount": 9800}],
    "subtotal": 9800, "tax_lines": [{"type": "CGST", "rate": 9, "amount": 882}, {"type": "SGST", "rate": 9, "amount": 882}],
    "total": 11564,
    "confidence": {"supplier_name": 0.99, "total": 0.97, "due_date": 0.6},
}


def fake(handler):
    return httpx.MockTransport(handler)


def ok_response(content, usage=None):
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}],
                                     "usage": usage or {"prompt_tokens": 1500, "completion_tokens": 400}})


@pytest.fixture
def doc():
    return document.load(SAMPLE, ocr=False)


def engine(handler, **kw):
    return ModelEngine(load_config(), transport=fake(handler), api_key=FAKE_KEY, **kw)


def test_reads_entry_and_counts_cost(doc):
    seen = {}

    def handler(req):
        seen["url"] = str(req.url)
        seen["auth"] = req.headers["authorization"]
        seen["body"] = json.loads(req.content)
        return ok_response(json.dumps(ENTRY))

    eng = engine(handler)
    res = eng.read(doc)
    cfg = load_config()
    m = cfg["models"][cfg["model_engine"]["model"]]
    assert seen["url"].endswith("/chat/completions")
    assert seen["auth"] == f"Bearer {FAKE_KEY}"
    body = seen["body"]
    assert body["model"] == m["id"]
    assert body["response_format"]["type"] == "json_schema"
    parts = body["messages"][1]["content"]
    assert any(p["type"] == "image_url" and p["image_url"]["url"].startswith("data:image/jpeg;base64,") for p in parts)
    assert res.entry["total"] == 11564.0
    assert res.entry["due_date"] == "2026-12-03"  # converted to ISO
    assert res.confidence["supplier_name"] == 0.99
    assert res.confidence["po_number"] == 0.5  # missing confidence -> neutral
    expected = 1500 / 1e6 * m["usd_per_million_input"] + 400 / 1e6 * m["usd_per_million_output"]
    assert res.usage["cost_usd"] == pytest.approx(expected, abs=1e-6)
    assert res.usage["tokens_in"] == 1500
    assert res.engine.startswith("model")


def test_fenced_json_is_accepted(doc):
    res = engine(lambda r: ok_response("```json\n" + json.dumps(ENTRY) + "\n```")).read(doc)
    assert res.entry["invoice_number"] == "BOS/26-27/0412"


def test_bad_json_is_a_clear_error(doc):
    with pytest.raises(ModelEngineError, match="valid JSON"):
        engine(lambda r: ok_response("sorry, I cannot")).read(doc)


def test_retries_once_on_503(doc):
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(503, json={"error": {"message": "busy"}}) if len(calls) == 1 else ok_response(json.dumps(ENTRY))

    res = engine(handler).read(doc)
    assert len(calls) == 2 and res.entry["total"] == 11564.0


def test_http_error_does_not_leak_key(doc):
    with pytest.raises(ModelEngineError) as ei:
        engine(lambda r: httpx.Response(401, json={"error": {"message": "invalid key"}})).read(doc)
    assert "401" in str(ei.value) and FAKE_KEY not in str(ei.value)


def test_timeout_is_reported(doc):
    def handler(req):
        raise httpx.ReadTimeout("slow", request=req)

    with pytest.raises(ModelEngineError, match="timed out"):
        engine(handler).read(doc)


def test_missing_key_message(doc, monkeypatch, tmp_path):
    cfg = load_config()
    env = cfg["providers"][cfg["model_engine"]["provider"]]["api_key_env"]
    monkeypatch.delenv(env, raising=False)
    monkeypatch.setattr("app.engines.llm.load_dotenv", lambda *a, **k: None)
    eng = ModelEngine(cfg, transport=fake(lambda r: ok_response("{}")))
    with pytest.raises(ModelEngineError, match=env):
        eng.read(doc)


def test_unknown_model_key():
    with pytest.raises(ModelEngineError):
        ModelEngine(load_config(), model_key="no-such-model")


def test_provider_reported_cost_wins(doc):
    res = engine(lambda r: ok_response(json.dumps(ENTRY), {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.0123})).read(doc)
    assert res.usage["cost_usd"] == 0.0123 and res.usage["cost_source"] == "provider"


def test_budget_stops_the_evaluation():
    from app.evaluate import evaluate

    class Paid(ModelEngine):
        def read(self, d):
            from app.engines.base import ReadResult
            from app.schema import empty_entry
            return ReadResult(empty_entry(), {}, "model (fake)", 0.0, usage={"cost_usd": 0.01})

    eng = Paid(load_config(), transport=fake(lambda r: ok_response("{}")), api_key=FAKE_KEY)
    rep = evaluate(eng, max_usd=0.025)
    assert rep["summary"]["invoices"] == 3 and rep["summary"]["stopped"]
