"""Checks: the trust layer. Every entry is checked before a person sees it.

Each check returns {"id", "label", "status", "message", "fields"} where status is
pass, warn, fail or skip. A field is flagged when a warn or fail check names it,
or when its confidence is below the configured threshold.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Callable

from app.parsing import normalise_tax_id, tax_id_kind
from app.schema import FIELDS, LABELS, REQUIRED

DEFAULTS = {"amount_tolerance": 0.05, "tax_tolerance_percent": 0.5, "low_confidence": 0.80, "max_invoice_age_days": 550}
KNOWN_CURRENCIES = {"INR", "USD", "EUR", "GBP", "AED", "SGD", "AUD", "CAD", "JPY", "CHF"}


def _r(id_, label, status, message, fields=()):
    return {"id": id_, "label": label, "status": status, "message": message, "fields": list(fields)}


def _fmt(v: float) -> str:
    return f"{v:,.2f}"


def supplier_key(entry: dict) -> str:
    tid = normalise_tax_id(entry.get("supplier_tax_id"))
    if tid:
        return "tax:" + tid
    name = re.sub(r"[^a-z0-9]", "", (entry.get("supplier_name") or "").lower())
    return "name:" + name


def number_key(entry: dict) -> str:
    return re.sub(r"[\s]", "", (entry.get("invoice_number") or "").upper())


def run_checks(entry: dict, confidence: dict | None = None, doubts: list | None = None,
               find_duplicate: Callable[[str, str], str | None] | None = None,
               today: date | None = None, settings: dict | None = None, confirmed: list | None = None) -> dict:
    s = {**DEFAULTS, **(settings or {})}
    tol = float(s["amount_tolerance"])
    today = today or date.today()
    confidence = confidence or {}
    out = []

    # 1. required fields
    missing = [f for f in REQUIRED if entry.get(f) in (None, "", [])]
    if missing:
        out.append(_r("required_fields", "Required fields", "fail",
                      "Missing: " + ", ".join(LABELS[f].lower() for f in missing) + ".", missing))
    else:
        out.append(_r("required_fields", "Required fields", "pass", "All required fields are filled."))

    items = entry.get("line_items") or []
    taxes = entry.get("tax_lines") or []
    sub, total = entry.get("subtotal"), entry.get("total")

    # 2. each line: quantity x rate = amount
    bad = []
    for i, li in enumerate(items, 1):
        q, r, a = li.get("quantity"), li.get("rate"), li.get("amount")
        if None in (q, r, a):
            bad.append(f"line {i} has an empty number")
        elif abs(q * r - a) > max(tol, abs(a) * 0.001):
            bad.append(f"line {i}: {q:g} x {_fmt(r)} = {_fmt(q * r)}, not {_fmt(a)}")
    if not items:
        out.append(_r("line_maths", "Line maths", "warn", "No line items were read.", ["line_items"]))
    elif bad:
        out.append(_r("line_maths", "Line maths", "fail", "; ".join(bad[:4]) + ".", ["line_items"]))
    else:
        out.append(_r("line_maths", "Line maths", "pass", f"{len(items)} lines: quantity x rate = amount."))

    # 3. lines add up to the subtotal
    amounts = [li.get("amount") for li in items if li.get("amount") is not None]
    if not amounts or sub is None:
        out.append(_r("lines_sum", "Lines add up", "skip", "Needs line items and a subtotal."))
    else:
        s_lines = round(sum(amounts), 2)
        if abs(s_lines - sub) <= tol:
            out.append(_r("lines_sum", "Lines add up", "pass", f"Lines add up to the subtotal {_fmt(sub)}."))
        else:
            out.append(_r("lines_sum", "Lines add up", "fail",
                          f"Lines add up to {_fmt(s_lines)} but the subtotal says {_fmt(sub)} "
                          f"(difference {_fmt(s_lines - sub)}). A line may be missing or misread.",
                          ["line_items", "subtotal"]))

    # 4. tax maths
    base = sub if sub is not None else (round(sum(amounts), 2) if amounts else None)
    if not taxes:
        out.append(_r("tax_maths", "Tax maths", "warn", "No tax lines were read. Check if the invoice has tax.",
                      ["tax_lines"]))
    elif base is None:
        out.append(_r("tax_maths", "Tax maths", "skip", "Needs a subtotal."))
    else:
        probs = []
        for t in taxes:
            rate, amt = t.get("rate"), t.get("amount")
            if rate is None or amt is None:
                probs.append(f"{t.get('type') or 'tax'} line has no rate or amount")
                continue
            exp = base * rate / 100
            if abs(exp - amt) > max(tol * 2, abs(exp) * float(s["tax_tolerance_percent"]) / 100):
                probs.append(f"{t.get('type')} {rate:g}% of {_fmt(base)} is {_fmt(exp)}, invoice says {_fmt(amt)}")
        types = [str(t.get("type") or "").upper() for t in taxes]
        if "IGST" in types and ({"CGST", "SGST", "UTGST"} & set(types)):
            probs.append("IGST together with CGST/SGST: a GST invoice has one or the other")
        if ("CGST" in types) != ("SGST" in types or "UTGST" in types):
            probs.append("CGST without SGST (or the other way round)")
        else:
            c = [t.get("rate") for t in taxes if str(t.get("type")).upper() == "CGST"]
            g = [t.get("rate") for t in taxes if str(t.get("type")).upper() in ("SGST", "UTGST")]
            if c and g and sorted(c) != sorted(g):
                probs.append("CGST and SGST rates are not equal")
        if probs:
            out.append(_r("tax_maths", "Tax maths", "fail", "; ".join(probs) + ".", ["tax_lines"]))
        else:
            out.append(_r("tax_maths", "Tax maths", "pass", "Tax amounts match their rates."))

    # 5. subtotal + tax = total
    if sub is None or total is None:
        out.append(_r("total_matches", "Total adds up", "skip", "Needs a subtotal and a total."))
    else:
        tax_sum = round(sum(t.get("amount") or 0 for t in taxes), 2)
        exp = round(sub + tax_sum, 2)
        diff = round(total - exp, 2)
        if abs(diff) <= tol:
            out.append(_r("total_matches", "Total adds up", "pass", f"Subtotal + tax = {_fmt(exp)} = total."))
        else:
            hint = " Could be a round-off line." if abs(diff) < 1 else ""
            out.append(_r("total_matches", "Total adds up", "fail",
                          f"Subtotal {_fmt(sub)} + tax {_fmt(tax_sum)} = {_fmt(exp)}, but the total says {_fmt(total)} "
                          f"(difference {_fmt(diff)}).{hint}", ["total"]))

    # 6. dates
    probs, flds = [], []
    try:
        inv = date.fromisoformat(entry["invoice_date"]) if entry.get("invoice_date") else None
    except ValueError:
        inv = None
        probs.append("invoice date is not a valid date")
        flds.append("invoice_date")
    try:
        due = date.fromisoformat(entry["due_date"]) if entry.get("due_date") else None
    except ValueError:
        due = None
        probs.append("due date is not a valid date")
        flds.append("due_date")
    if inv and inv > today:
        probs.append(f"invoice date {inv.isoformat()} is in the future")
        flds.append("invoice_date")
    if inv and inv < today - timedelta(days=int(s["max_invoice_age_days"])):
        probs.append(f"invoice date {inv.isoformat()} is more than {s['max_invoice_age_days']} days old")
        flds.append("invoice_date")
    if inv and due and due < inv:
        probs.append(f"due date {due.isoformat()} is before the invoice date {inv.isoformat()}")
        flds += ["due_date", "invoice_date"]
    if probs:
        out.append(_r("date_sanity", "Dates make sense", "warn", "; ".join(probs).capitalize() + ".", sorted(set(flds))))
    elif inv:
        out.append(_r("date_sanity", "Dates make sense", "pass", "Dates are in a sensible range."))
    else:
        out.append(_r("date_sanity", "Dates make sense", "skip", "No invoice date."))

    # 7. dates that could be read two ways (raised by the reading engine)
    amb = [d for d in (doubts or []) if d.get("field") in ("invoice_date", "due_date")]
    if amb:
        out.append(_r("date_order_ambiguous", "Day and month order", "warn", " ".join(d["message"] for d in amb),
                      [d["field"] for d in amb]))

    # 8. duplicate
    if find_duplicate and entry.get("invoice_number"):
        other = find_duplicate(supplier_key(entry), number_key(entry))
        if other:
            out.append(_r("duplicate", "Not a duplicate", "fail",
                          f"Same supplier and invoice number as {other}. It may be a second copy.",
                          ["invoice_number", "supplier_tax_id"]))
        else:
            out.append(_r("duplicate", "Not a duplicate", "pass", "No earlier invoice with this supplier and number."))
    else:
        out.append(_r("duplicate", "Not a duplicate", "skip", "Needs an invoice number."))

    # 9. tax id format
    tid = entry.get("supplier_tax_id")
    if not tid:
        out.append(_r("tax_id_format", "Tax id format", "warn", "No supplier tax id was read.", ["supplier_tax_id"]))
    else:
        kind, ok = tax_id_kind(tid)
        if kind == "GSTIN" and not ok:
            out.append(_r("tax_id_format", "Tax id format", "fail",
                          f"{normalise_tax_id(tid)} does not pass the GSTIN check digit test. A character is wrong.",
                          ["supplier_tax_id"]))
        elif kind == "unknown" or not ok:
            out.append(_r("tax_id_format", "Tax id format", "warn",
                          f"{tid} does not look like a GSTIN, VAT number or EIN.", ["supplier_tax_id"]))
        else:
            out.append(_r("tax_id_format", "Tax id format", "pass", f"Valid {kind} format."))

    # 10. fields usually present but left empty
    empty = [f for f in ("subtotal", "due_date", "po_number") if entry.get(f) in (None, "")
             and f not in (confirmed or [])]
    if empty:
        out.append(_r("empty_fields", "Empty fields", "warn",
                      "Not found on the page: " + ", ".join(LABELS[f].lower() for f in empty)
                      + ". Fine if the invoice really has none.", empty))

    # 11. currency
    cur = entry.get("currency")
    if cur and cur.upper() not in KNOWN_CURRENCIES:
        out.append(_r("currency", "Currency", "warn", f"{cur} is not a currency code this tool knows.", ["currency"]))

    # 12. confidence
    low = [f for f in FIELDS if f in confidence and confidence[f] is not None and confidence[f] < s["low_confidence"]
           and entry.get(f) not in (None, "", [])]
    if low:
        out.append(_r("confidence", "Read with confidence", "warn",
                      "Low confidence: " + ", ".join(LABELS[f].lower() for f in low) + ". Compare with the page.", low))
    else:
        out.append(_r("confidence", "Read with confidence", "pass", "Every filled field was read with good confidence."))

    flags: dict[str, list] = {}
    for c in out:
        if c["status"] in ("warn", "fail"):
            for f in c["fields"]:
                flags.setdefault(f, []).append({"id": c["id"], "status": c["status"],
                                                "message": c["message"] if c["id"] != "confidence" else "Low confidence"})
    needs = any(c["status"] in ("warn", "fail") for c in out)
    return {"checks": out, "flags": flags, "needs_review": needs,
            "failed": [c["id"] for c in out if c["status"] in ("warn", "fail")]}
