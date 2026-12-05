import json

import pytest

from app import document
from app.config import ROOT
from app.engines.offline import OfflineEngine
from app.evaluate import field_match
from app.schema import FIELDS

S = ROOT / "samples"
TEXT_SAMPLES = ["inv01", "inv02", "inv03", "inv04", "inv07", "inv09", "inv10", "inv11", "inv13", "inv15"]


def truth(sid):
    return json.loads((S / "truth" / f"{sid}.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("sid", TEXT_SAMPLES)
def test_text_layer_samples_read_right(sid):
    t = truth(sid)
    res = OfflineEngine().read(document.load(S / "invoices" / t["file"], ocr=False))
    wrong = [f for f in FIELDS if not field_match(f, res.entry.get(f), t["entry"].get(f))]
    assert wrong == [], wrong


def test_us_date_is_flagged_as_ambiguous():
    t = truth("inv10")
    res = OfflineEngine().read(document.load(S / "invoices" / t["file"], ocr=False))
    assert any(d["field"] == "due_date" for d in res.doubts)


def test_no_text_and_no_ocr_gives_empty_entry():
    res = OfflineEngine().read(document.load(S / "invoices" / "inv05.pdf", ocr=False))
    assert res.entry["total"] is None and res.notes


@pytest.mark.skipif(not document.tesseract_available(), reason="Tesseract not installed")
def test_scanned_page_reads_total_with_ocr():
    t = truth("inv05")
    res = OfflineEngine().read(document.load(S / "invoices" / t["file"]))
    assert res.source == "ocr"
    assert field_match("total", res.entry["total"], t["entry"]["total"])
