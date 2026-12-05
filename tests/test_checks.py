import copy
from datetime import date

from app.checks import run_checks
from app.parsing import gstin_check_char

TODAY = date(2026, 12, 5)
G = "36ABCDE1234F1Z" + gstin_check_char("36ABCDE1234F1Z")
GOOD = {
    "supplier_name": "Example Supplier", "supplier_tax_id": G, "invoice_number": "A-1", "invoice_date": "2026-11-03",
    "due_date": "2026-12-03", "po_number": "PO-1", "currency": "INR",
    "line_items": [{"description": "Thing", "code": "4802", "quantity": 2, "rate": 50.0, "amount": 100.0},
                   {"description": "Other", "code": "4820", "quantity": 1, "rate": 100.0, "amount": 100.0}],
    "subtotal": 200.0, "tax_lines": [{"type": "CGST", "rate": 9, "amount": 18.0}, {"type": "SGST", "rate": 9, "amount": 18.0}],
    "total": 236.0,
}


def status(res, cid):
    return next((c["status"] for c in res["checks"] if c["id"] == cid), None)


def run(e, **kw):
    return run_checks(e, {}, today=TODAY, **kw)


def test_clean_entry_passes():
    res = run(GOOD, find_duplicate=lambda s, n: None)
    assert not res["needs_review"], res["failed"]


def test_total_mismatch():
    e = copy.deepcopy(GOOD); e["total"] = 1236.0
    res = run(e)
    assert status(res, "total_matches") == "fail" and "total" in res["flags"]


def test_lines_do_not_add_up():
    e = copy.deepcopy(GOOD); e["subtotal"] = 250.0
    assert status(run(e), "lines_sum") == "fail"


def test_line_maths():
    e = copy.deepcopy(GOOD); e["line_items"][0]["amount"] = 120.0
    assert status(run(e), "line_maths") == "fail"


def test_tax_maths_and_gst_rules():
    e = copy.deepcopy(GOOD); e["tax_lines"][0]["amount"] = 12.0
    assert status(run(e), "tax_maths") == "fail"
    e = copy.deepcopy(GOOD); e["tax_lines"].append({"type": "IGST", "rate": 18, "amount": 36.0})
    assert "IGST together" in next(c for c in run(e)["checks"] if c["id"] == "tax_maths")["message"]
    e = copy.deepcopy(GOOD); e["tax_lines"] = [{"type": "VAT", "rate": 20, "amount": 40.0}]; e["total"] = 240.0
    assert status(run(e), "tax_maths") == "pass"


def test_missing_required():
    e = copy.deepcopy(GOOD); e["invoice_number"] = None
    res = run(e)
    assert status(res, "required_fields") == "fail" and "invoice_number" in res["flags"]


def test_dates():
    e = copy.deepcopy(GOOD); e["due_date"] = "2026-10-01"
    assert status(run(e), "date_sanity") == "warn"
    e = copy.deepcopy(GOOD); e["invoice_date"] = "2027-01-01"; e["due_date"] = None
    assert "future" in next(c for c in run(e)["checks"] if c["id"] == "date_sanity")["message"]


def test_duplicate():
    res = run(GOOD, find_duplicate=lambda s, n: "invoice 1 (a.pdf)")
    assert status(res, "duplicate") == "fail"


def test_bad_gstin():
    e = copy.deepcopy(GOOD); e["supplier_tax_id"] = G[:-1] + ("0" if G[-1] != "0" else "1")
    assert status(run(e), "tax_id_format") == "fail"


def test_low_confidence_flags_field():
    res = run_checks(GOOD, {"invoice_date": 0.4}, today=TODAY)
    assert status(res, "confidence") == "warn"
    assert res["flags"]["invoice_date"][0]["id"] == "confidence"


def test_ambiguous_date_doubt():
    res = run_checks(GOOD, {}, [{"field": "due_date", "message": "could be either"}], today=TODAY)
    assert status(res, "date_order_ambiguous") == "warn"


def test_empty_optional_fields_can_be_confirmed():
    e = copy.deepcopy(GOOD); e["po_number"] = None
    assert status(run(e), "empty_fields") == "warn"
    assert status(run(e, confirmed=["po_number"]), "empty_fields") is None
