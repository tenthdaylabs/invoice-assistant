"""Run an engine over the sample invoices and compare with the ground truth."""
from __future__ import annotations

import difflib
import json
import re
import time
from datetime import date, datetime
from pathlib import Path

from app import document
from app.checks import number_key, run_checks, supplier_key
from app.config import ROOT, load_config
from app.engines.base import Engine, get_engine
from app.parsing import normalise_tax_id
from app.schema import FIELDS, LABELS

SAMPLES = ROOT / "samples"


def load_truths(samples: Path = SAMPLES) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((samples / "truth").glob("*.json"))]


def _s(v) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip().casefold()


def _num_eq(a, b) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return abs(float(a) - float(b)) <= 0.01


def field_match(f: str, got, exp) -> bool:
    if f in ("subtotal", "total"):
        return _num_eq(got, exp)
    if f == "supplier_tax_id":
        return (normalise_tax_id(got) or None) == (normalise_tax_id(exp) or None)
    if f in ("invoice_number", "po_number"):
        return _s(got).upper() == _s(exp).upper()  # a stray space is a real error in an export
    if f == "supplier_name":
        return re.sub(r"[^a-z0-9& ]", "", _s(got)) == re.sub(r"[^a-z0-9& ]", "", _s(exp))
    if f == "line_items":
        got, exp = got or [], exp or []
        if len(got) != len(exp):
            return False
        for g, e in zip(got, exp):
            if not (_num_eq(g.get("quantity"), e["quantity"]) and _num_eq(g.get("rate"), e["rate"])
                    and _num_eq(g.get("amount"), e["amount"])):
                return False
            if re.sub(r"\s", "", _s(g.get("code"))) != re.sub(r"\s", "", _s(e.get("code"))):
                return False
            if difflib.SequenceMatcher(None, _s(g.get("description")), _s(e["description"])).ratio() < 0.85:
                return False
        return True
    if f == "tax_lines":
        got, exp = got or [], exp or []
        if len(got) != len(exp):
            return False
        key = lambda t: (_s(t.get("type")), t.get("rate") or 0)  # noqa: E731
        return all(_s(g.get("type")) == _s(e["type"]) and _num_eq(g.get("rate"), e["rate"]) and
                   _num_eq(g.get("amount"), e["amount"]) for g, e in zip(sorted(got, key=key), sorted(exp, key=key)))
    return _s(got) == _s(exp)


def _short(f, v):
    if f == "line_items":
        return f"{len(v or [])} lines"
    if f == "tax_lines":
        return ", ".join(f"{t.get('type')} {t.get('rate')}% {t.get('amount')}" for t in (v or [])) or "none"
    return "empty" if v in (None, "") else str(v)


def evaluate(engine: Engine | str = "offline", samples: Path = SAMPLES, settings: dict | None = None,
             progress=None, max_usd: float | None = None) -> dict:
    cfg = load_config()
    eng = engine if isinstance(engine, Engine) else get_engine(engine, cfg)
    settings = settings or cfg.get("checks", {})
    truths = load_truths(samples)
    seen: dict[tuple, str] = {}
    rows = []
    started = time.perf_counter()
    spent, stopped = 0.0, None
    for n, t in enumerate(truths, 1):
        if max_usd is not None and spent >= max_usd:
            stopped = f"Stopped before {t['id']}: spent ${spent:.4f}, budget ${max_usd:.4f}."
            break
        path = samples / "invoices" / t["file"]
        t0 = time.perf_counter()
        error = None
        try:
            doc = document.load(path)
            res = eng.read(doc)
            entry, conf, doubts, usage, source, notes = res.entry, res.confidence, res.doubts, res.usage, res.source, res.notes
        except Exception as exc:  # an engine failure is a result too
            if n == 1 and not isinstance(engine, Engine) and engine != "offline":
                raise  # the first call failed: do not repeat a broken setup 17 times
            error = f"{type(exc).__name__}: {exc}"
            entry, conf, doubts, usage, source, notes = {f: None for f in FIELDS}, {}, [], {}, "", []
        secs = time.perf_counter() - t0
        spent += float((usage or {}).get("cost_usd") or 0)
        as_of = date.fromisoformat(t.get("as_of", date.today().isoformat()))
        ck = run_checks(entry, conf, doubts, lambda s, k: seen.get((s, k)), today=as_of, settings=settings)
        if entry.get("invoice_number"):
            seen.setdefault((supplier_key(entry), number_key(entry)), t["id"])
        exp = t["entry"]
        fields = {}
        for f in FIELDS:
            ok = field_match(f, entry.get(f), exp.get(f))
            fields[f] = {"right": ok, "flagged": f in ck["flags"], "got": _short(f, entry.get(f)),
                         "expected": _short(f, exp.get(f)), "confidence": conf.get(f)}
        wrong = [f for f in FIELDS if not fields[f]["right"]]
        wrong_unflagged = [f for f in wrong if not fields[f]["flagged"]]
        expected_flags = t.get("expect_flags", [])
        missed = [x for x in expected_flags if x not in ck["failed"]]
        flagged = ck["needs_review"]
        if error:
            outcome = "error"
        elif not wrong and not flagged:
            outcome = "right, no flags"
        elif not wrong:
            outcome = "right, flagged for a look"
        elif not wrong_unflagged:
            outcome = "wrong, and every wrong field was flagged"
        elif flagged:
            outcome = "wrong, some wrong fields not flagged"
        else:
            outcome = "wrong, not flagged"
        reasons = []
        if error:
            reasons.append(error)
        for f in wrong:
            reasons.append(f"{LABELS[f]}: read '{fields[f]['got']}', expected '{fields[f]['expected']}'"
                           + ("" if fields[f]["flagged"] else " (NOT flagged)"))
        for x in missed:
            reasons.append(f"Known problem not caught: {x}")
        rows.append({
            "id": t["id"], "file": t["file"], "note": t["note"], "tags": t.get("tags", []), "source": source,
            "seconds": round(secs, 2), "fields_right": len(FIELDS) - len(wrong), "fields_total": len(FIELDS),
            "wrong_fields": wrong, "wrong_not_flagged": wrong_unflagged, "flags": ck["failed"],
            "expected_flags": expected_flags, "expected_flags_missed": missed, "outcome": outcome,
            "pass": not wrong and not missed and not error, "reasons": reasons, "fields": fields, "usage": usage,
            "notes": notes,
        })
        if progress:
            progress(n, len(truths), rows[-1])

    per_field = {f: round(sum(r["fields"][f]["right"] for r in rows) / len(rows), 3) for f in FIELDS} if rows else {}
    tok_in = sum((r["usage"] or {}).get("tokens_in", 0) for r in rows)
    tok_out = sum((r["usage"] or {}).get("tokens_out", 0) for r in rows)
    cost = sum((r["usage"] or {}).get("cost_usd", 0) or 0 for r in rows)
    outcomes = {}
    for r in rows:
        outcomes[r["outcome"]] = outcomes.get(r["outcome"], 0) + 1
    summary = {
        "engine": eng.name, "engine_detail": getattr(eng, "detail", eng.name),
        "ocr_available": document.tesseract_available(),
        "run_at": datetime.now().astimezone().isoformat(timespec="seconds"), "invoices": len(rows),
        "passed": sum(r["pass"] for r in rows),
        "all_fields_right": sum(not r["wrong_fields"] for r in rows),
        "flagged": sum(bool(r["flags"]) for r in rows),
        "with_wrong_fields": sum(bool(r["wrong_fields"]) for r in rows),
        "wrong_and_not_flagged": sum(bool(r["wrong_not_flagged"]) for r in rows),
        "known_problems": sum(len(r["expected_flags"]) for r in rows),
        "known_problems_caught": sum(len(r["expected_flags"]) - len(r["expected_flags_missed"]) for r in rows),
        "fields_right": sum(r["fields_right"] for r in rows), "fields_total": sum(r["fields_total"] for r in rows),
        "seconds_total": round(time.perf_counter() - started, 2),
        "seconds_per_invoice": round(sum(r["seconds"] for r in rows) / len(rows), 2) if rows else 0,
        "tokens_in": tok_in, "tokens_out": tok_out, "cost_usd": round(cost, 6), "outcomes": outcomes,
        "cost_source": sorted({(r["usage"] or {}).get("cost_source", "") for r in rows} - {""}),
        "model": next(((r["usage"] or {}).get("model") for r in rows if (r["usage"] or {}).get("model")), None),
        "stopped": stopped, "samples_total": len(truths),
    }
    return {"summary": summary, "per_field": per_field, "invoices": rows}


def to_markdown(rep: dict) -> str:
    s = rep["summary"]
    L = [f"# Evaluation: {s['engine_detail']} engine", "",
         f"Run at {s['run_at']} on {s['invoices']} sample invoices (all invented). "
         f"OCR available: {'yes' if s['ocr_available'] else 'no'}.", "",
         ("Read this first: the offline rules were written while looking at these sample layouts, except "
          "inv16 and inv17, which use a layout the rules were not tuned for. So the offline numbers are a best case. "
          "Expect worse results on invoices from other suppliers." if s["engine"] == "offline" else
          "Read this first: the model was not tuned on these samples (one generic prompt), but 17 invented invoices "
          "are a small test. Model answers can change between runs and model versions."), "",
         "## Summary", "",
         f"- Invoices with every field right: {s['all_fields_right']} of {s['invoices']}",
         f"- Invoices that passed (every field right and every known problem caught): {s['passed']} of {s['invoices']}",
         f"- Fields right: {s['fields_right']} of {s['fields_total']} ({100 * s['fields_right'] / max(1, s['fields_total']):.1f}%)",
         f"- Invoices flagged for review: {s['flagged']}",
         f"- Invoices with a wrong field: {s['with_wrong_fields']}; of those, with a wrong field that was NOT flagged: "
         f"{s['wrong_and_not_flagged']}",
         f"- Known problems planted in the samples: {s['known_problems']}, caught by the checks: {s['known_problems_caught']}",
         f"- Seconds per invoice: {s['seconds_per_invoice']} (total {s['seconds_total']} s)"]
    if s.get("model"):
        L.append(f"- Model: {s['model']}")
    if s["tokens_in"] or s["cost_usd"]:
        L.append(f"- Tokens: {s['tokens_in']} in, {s['tokens_out']} out. Cost: ${s['cost_usd']:.4f} "
                 f"(${s['cost_usd'] / max(1, s['invoices']):.5f} per invoice; source: {', '.join(s.get('cost_source') or ['n/a'])})")
    if s.get("stopped"):
        L.append(f"- RUN STOPPED EARLY: {s['stopped']} Only {s['invoices']} of {s['samples_total']} invoices were read.")
    L += ["", "## Match rate per field", "", "| Field | Right |", "|---|---|"]
    for f, v in rep["per_field"].items():
        L.append(f"| {LABELS[f]} | {round(v * s['invoices'])}/{s['invoices']} ({v * 100:.0f}%) |")
    L += ["", "## Per invoice", "", "| Invoice | What is hard | Read from | Fields right | Flags raised | Result | Seconds | Cost (USD) |",
          "|---|---|---|---|---|---|---|---|"]
    for r in rep["invoices"]:
        c = (r["usage"] or {}).get("cost_usd")
        L.append(f"| {r['id']} | {', '.join(r['tags'])} | {r['source']} | {r['fields_right']}/{r['fields_total']} | "
                 f"{', '.join(r['flags']) or 'none'} | {'PASS' if r['pass'] else 'FAIL'}: {r['outcome']} | {r['seconds']} | "
                 f"{'' if c is None else f'{c:.5f}'} |")
    hard = {r["id"]: r for r in rep["invoices"] if r["id"] in ("inv06", "inv16", "inv17")}
    if hard:
        L += ["", "## The three hardest cases", ""]
        for k in ("inv06", "inv16", "inv17"):
            if k in hard:
                r = hard[k]
                L.append(f"- **{k}** ({r['note']}) Read from {r['source']}: {r['fields_right']}/{r['fields_total']} fields right, "
                         f"flags: {', '.join(r['flags']) or 'none'}. {'PASS' if r['pass'] else 'FAIL'}: {r['outcome']}."
                         + (f" Wrong: {'; '.join(r['reasons'])}." if r['reasons'] else ""))
    fails = [r for r in rep["invoices"] if r["reasons"]]
    if fails:
        L += ["", "## What went wrong", ""]
        for r in fails:
            L.append(f"### {r['id']} ({r['note']})")
            L += [f"- {x}" for x in r["reasons"]]
            L.append("")
    L += ["", "Sample documents only. Every supplier, buyer and number in them is invented.", ""]
    return "\n".join(L)
