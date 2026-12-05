"""Small parsers shared by the engines and the checks: amounts, dates, tax ids."""
from __future__ import annotations

import re
from datetime import date

MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8,
    "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
}

CURRENCY_SYMBOLS = {"€": "EUR", "£": "GBP", "$": "USD", "₹": "INR"}
CURRENCY_CODES = ("INR", "USD", "EUR", "GBP", "AED", "SGD")


# ---------------------------------------------------------------- amounts

def detect_decimal_comma(text: str) -> bool:
    """True when the document writes 1.234,56 instead of 1,234.56."""
    comma = len(re.findall(r"\d\.\d{3},\d{2}(?!\d)|(?<![\d.,])\d{1,3},\d{2}(?![\d,.])", text))
    dot = len(re.findall(r"\d,\d{3}\.\d{2}(?!\d)|(?<![\d.,])\d{1,3}\.\d{2}(?![\d,.])", text))
    return comma > dot


def parse_amount(token: str, decimal_comma: bool = False) -> float | None:
    """Parse '1,23,456.00', '$1,234.50', '1.234,50 €' or '(12.00)'. None if not a number."""
    if token is None:
        return None
    s = str(token).strip()
    for sym in list(CURRENCY_SYMBOLS) + list(CURRENCY_CODES) + ["Rs.", "Rs", "/-"]:
        s = s.replace(sym, "")
    s = s.strip().strip(":")
    neg = s.startswith("(") and s.endswith(")") or s.startswith("-")
    s = s.strip("()-+ ")
    if not s or not re.fullmatch(r"[\d.,\s']+", s) or not re.search(r"\d", s):
        return None
    s = s.replace(" ", "").replace("'", "")
    if decimal_comma:
        s = s.replace(".", "").replace(",", ".")
    else:
        s = s.replace(",", "")
    if s.count(".") > 1:
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    return -v if neg else v


def is_amount_token(token: str, decimal_comma: bool = False) -> bool:
    return parse_amount(token, decimal_comma) is not None


def money_equal(a: float | None, b: float | None, tol: float = 0.01) -> bool:
    if a is None or b is None:
        return False
    return abs(float(a) - float(b)) <= tol + 1e-9


# ---------------------------------------------------------------- dates

def _mk(y: int, m: int, d: int) -> str | None:
    if y < 100:
        y += 2000
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return None


def parse_date(text: str, month_first: bool = False) -> tuple[str | None, bool]:
    """Return (ISO date, ambiguous). ambiguous is True when day and month could be swapped."""
    if not text:
        return None, False
    s = text.strip().lower().replace(",", " ")
    s = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", s)
    s = re.sub(r"\s+", " ", s)

    m = re.search(r"\b(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\b", s)
    if m:
        return _mk(int(m[1]), int(m[2]), int(m[3])), False

    m = re.search(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})\b", s)
    if m:
        a, b, y = int(m[1]), int(m[2]), int(m[3])
        if a > 12 and b <= 12:
            return _mk(y, b, a), False
        if b > 12 and a <= 12:
            return _mk(y, a, b), False
        ambiguous = a != b
        return (_mk(y, a, b) if month_first else _mk(y, b, a)), ambiguous

    mon = r"(jan|feb|mar|apr|may|jun|jul|aug|sept|sep|oct|nov|dec)[a-z]*\.?"
    m = re.search(r"\b(\d{1,2})[ -]" + mon + r"[ -](\d{2,4})\b", s)
    if m:
        return _mk(int(m[3]), MONTHS[m[2]], int(m[1])), False
    m = re.search(r"\b" + mon + r" (\d{1,2}) (\d{2,4})\b", s)
    if m:
        return _mk(int(m[3]), MONTHS[m[1]], int(m[2])), False
    return None, False


# ---------------------------------------------------------------- tax ids

GSTIN_RE = re.compile(r"\b(\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z])\b")
_GST_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def gstin_check_char(first14: str) -> str:
    total = 0
    for i, c in enumerate(first14):
        prod = _GST_CHARS.index(c) * (1 if i % 2 == 0 else 2)
        total += prod // 36 + prod % 36
    return _GST_CHARS[(36 - total % 36) % 36]


def gstin_valid(gstin: str) -> bool:
    g = (gstin or "").strip().upper()
    if not re.fullmatch(r"\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]", g):
        return False
    if not 1 <= int(g[:2]) <= 38 and g[:2] != "97":
        return False
    return gstin_check_char(g[:14]) == g[14]


VAT_PATTERNS = {
    "GB": r"GB(\d{9}|\d{12})",
    "DE": r"DE\d{9}",
    "FR": r"FR[0-9A-Z]{2}\d{9}",
    "NL": r"NL\d{9}B\d{2}",
    "IE": r"IE\d{7}[A-Z]{1,2}",
    "AE": r"\d{15}",
}


def normalise_tax_id(v: str | None) -> str | None:
    if not v:
        return v
    return re.sub(r"[\s]", "", v.strip().upper())


def tax_id_kind(v: str | None) -> tuple[str, bool]:
    """Return (kind, valid). kind is GSTIN, VAT, EIN or unknown."""
    t = normalise_tax_id(v) or ""
    if re.fullmatch(r"\d{2}[A-Z0-9]{13}", t) and re.match(r"\d{2}[A-Z]{5}", t):
        return "GSTIN", gstin_valid(t)
    if re.fullmatch(r"\d{2}-\d{7}", t):
        return "EIN", True
    for cc, pat in VAT_PATTERNS.items():
        if cc != "AE" and t.startswith(cc):
            return "VAT", re.fullmatch(pat, t) is not None
    return "unknown", False
