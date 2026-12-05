"""The accounts entry: field list, JSON schema and helpers."""
from __future__ import annotations

FIELDS = [
    "supplier_name", "supplier_tax_id", "invoice_number", "invoice_date", "due_date", "po_number",
    "currency", "line_items", "subtotal", "tax_lines", "total",
]
REQUIRED = ["supplier_name", "invoice_number", "invoice_date", "currency", "total"]

LABELS = {
    "supplier_name": "Supplier name",
    "supplier_tax_id": "Supplier tax id",
    "invoice_number": "Invoice number",
    "invoice_date": "Invoice date",
    "due_date": "Due date",
    "po_number": "PO number",
    "currency": "Currency",
    "line_items": "Line items",
    "subtotal": "Subtotal",
    "tax_lines": "Tax",
    "total": "Total",
}


def empty_entry() -> dict:
    return {f: ([] if f in ("line_items", "tax_lines") else None) for f in FIELDS}


_num = {"type": ["number", "null"]}
_str = {"type": ["string", "null"]}

ENTRY_JSON_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": FIELDS,
    "properties": {
        "supplier_name": _str,
        "supplier_tax_id": {"type": ["string", "null"], "description": "GSTIN, VAT number or other tax id of the supplier, not the buyer"},
        "invoice_number": _str,
        "invoice_date": {"type": ["string", "null"], "description": "ISO date YYYY-MM-DD"},
        "due_date": {"type": ["string", "null"], "description": "ISO date YYYY-MM-DD"},
        "po_number": _str,
        "currency": {"type": ["string", "null"], "description": "ISO 4217 code such as INR, USD, EUR, GBP"},
        "line_items": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["description", "code", "quantity", "rate", "amount"],
                "properties": {
                    "description": _str, "code": {"type": ["string", "null"], "description": "HSN, SAC or item code"},
                    "quantity": _num, "rate": _num, "amount": _num,
                },
            },
        },
        "subtotal": _num,
        "tax_lines": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["type", "rate", "amount"],
                "properties": {
                    "type": {"type": ["string", "null"], "description": "CGST, SGST, IGST, VAT or Sales tax"},
                    "rate": {"type": ["number", "null"], "description": "percent, for example 9 for 9%"},
                    "amount": _num,
                },
            },
        },
        "total": _num,
        "confidence": {
            "type": "object",
            "description": "Your confidence from 0 to 1 for each field",
            "additionalProperties": {"type": "number"},
        },
    },
}


def coerce_entry(raw: dict) -> dict:
    """Make a loosely typed entry (from a form or a model) into the canonical shape."""
    e = empty_entry()
    for f in FIELDS:
        if f in raw:
            e[f] = raw[f]
    for f in ("supplier_name", "supplier_tax_id", "invoice_number", "invoice_date", "due_date", "po_number", "currency"):
        v = e[f]
        e[f] = (str(v).strip() or None) if v is not None else None
    if e["currency"]:
        e["currency"] = e["currency"].upper()
    for f in ("subtotal", "total"):
        e[f] = _to_num(e[f])
    e["line_items"] = [
        {"description": (str(li.get("description") or "").strip() or None),
         "code": (str(li.get("code") or "").strip() or None),
         "quantity": _to_num(li.get("quantity")), "rate": _to_num(li.get("rate")), "amount": _to_num(li.get("amount"))}
        for li in (e["line_items"] or []) if isinstance(li, dict)
    ]
    e["tax_lines"] = [
        {"type": (str(t.get("type") or "").strip() or None), "rate": _to_num(t.get("rate")), "amount": _to_num(t.get("amount"))}
        for t in (e["tax_lines"] or []) if isinstance(t, dict)
    ]
    return e


def _to_num(v):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace(",", "").strip())
    except ValueError:
        return None
