from app import document
from app.evaluate import evaluate, to_markdown


def test_offline_evaluation_runs_and_is_honest():
    rep = evaluate("offline")
    s = rep["summary"]
    assert s["invoices"] >= 15
    by = {r["id"]: r for r in rep["invoices"]}
    # planted problems on text-layer invoices are caught
    for sid, flag in [("inv07", "total_matches"), ("inv08", "required_fields"), ("inv12", "duplicate"),
                      ("inv14", "tax_id_format"), ("inv15", "tax_maths")]:
        assert flag in by[sid]["flags"], (sid, by[sid]["flags"])
    # the untuned layout is read badly, and that shows up as failures, not silent passes
    assert not by["inv16"]["pass"] and by["inv16"]["flags"]
    md = to_markdown(rep)
    assert "Match rate per field" in md and "inv16" in md
    if document.tesseract_available():
        assert by["inv05"]["source"] == "ocr"
