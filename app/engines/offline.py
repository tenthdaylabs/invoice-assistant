"""Offline engine: PDF text layer (or Tesseract OCR) plus plain rules. No key, no network."""
from __future__ import annotations

import re
import time
from collections import Counter

from app.document import Document, Line, group_lines
from app.engines.base import Engine, ReadResult
from app.parsing import (CURRENCY_CODES, CURRENCY_SYMBOLS, GSTIN_RE, detect_decimal_comma, normalise_tax_id,
                         parse_amount, parse_date)
from app.schema import FIELDS, empty_entry

LABELS = {
    "invoice_number": [["invoice", "no"], ["invoice", "number"], ["invoice", "#"], ["invoice", "num"],
                       ["inv", "no"], ["bill", "no"], ["bill", "number"], ["invoice", "no."]],
    "invoice_date": [["invoice", "date"], ["date", "of", "issue"], ["issue", "date"], ["dated"], ["bill", "date"], ["date"]],
    "due_date": [["due", "date"], ["payment", "due", "by"], ["payment", "due"], ["due", "by"], ["due"]],
    "po_number": [["po", "no"], ["po", "number"], ["purchase", "order"], ["order", "ref"], ["your", "order", "ref"],
                  ["p.o", "no"], ["po"], ["order", "no"]],
    "tax_id": [["gstin"], ["gstin/uin"], ["vat", "no"], ["vat", "reg", "no"], ["vat", "number"], ["ein"], ["tax", "id"],
               ["ust-idnr"]],
    "_stop": [["place", "of", "supply"], ["amounts", "in"], ["pan"], ["phone"], ["email"], ["state"], ["buyer"]],
}
LINE_START_ONLY = {("date",), ("due",), ("po",), ("dated",)}
BUYER_MARKERS = ("bill to", "billed to", "buyer", "ship to", "customer", "sold to", "invoice to")
TITLE_WORDS = {"invoice", "tax", "bill", "receipt", "original", "duplicate", "copy", "proforma", "for"}
SUBTOTAL_LABELS = ("subtotal", "sub total", "sub-total", "taxable value", "taxable amount", "net amount",
                   "total before tax", "amount before tax", "net total")
TOTAL_LABELS = ("grand total", "total due", "balance due", "amount due", "invoice total", "total amount", "total payable",
                "total")
TAX_WORDS = {"CGST": "CGST", "SGST": "SGST", "UTGST": "UTGST", "IGST": "IGST", "VAT": "VAT", "GST": "GST",
             "MWST": "VAT", "TVA": "VAT"}
HEADER_DESC = ("description", "item", "particulars", "items", "product", "details")
CODE_HEADERS = ("hsn", "sac", "code", "hsn/sac", "sac/hsn", "sku", "hsn/sac", "sac code")


def _norm(t: str) -> str:
    return t.lower().strip(":.,;").replace("no.", "no")


def _label_at(words, i):
    """Return (field, length) if a known label starts at word i."""
    toks = [_norm(w.text) for w in words[i:i + 4]]
    best = None
    for fld, variants in LABELS.items():
        for v in variants:
            if toks[: len(v)] == v:
                if tuple(v) in LINE_START_ONLY and i != 0:
                    if not (i > 0 and words[i].x0 - words[i - 1].x1 > 25):
                        continue
                if best is None or len(v) > best[1]:
                    best = (fld, len(v))
    return best


class OfflineEngine(Engine):
    name = "offline"

    def read(self, doc: Document) -> ReadResult:
        t0 = time.perf_counter()
        lines: list[Line] = []
        for i, p in enumerate(doc.pages):
            lines.extend(group_lines(p.words, i))
        entry, conf, ev, notes, doubts = empty_entry(), {f: 0.0 for f in FIELDS}, {}, [], []
        if doc.source in ("ocr", "mixed"):
            notes.append("No text layer on at least one page: read with OCR.")
        if not lines:
            notes.append("No text found. Tesseract OCR is not installed or the page is blank.")
            return ReadResult(entry, conf, self.name, time.perf_counter() - t0, ev, notes, {}, doc.source, doubts)

        text = "\n".join(l.text for l in lines)
        dc = detect_decimal_comma(text)
        if dc:
            notes.append("Numbers use a decimal comma (1.234,56).")
        self._currency(lines, text, entry, conf, ev)
        month_first = entry["currency"] == "USD"
        kv = self._key_values(lines)
        buyer_lines = self._buyer_block(lines)

        for fld in ("invoice_number", "po_number"):
            if kv.get(fld):
                val, c, raw = kv[fld][0]
                entry[fld], conf[fld], ev[fld] = val, c, raw
        for fld in ("invoice_date", "due_date"):
            for val, c, raw in kv.get(fld, []):
                iso, amb = parse_date(val, month_first)
                amb = amb and month_first  # day first is the norm for INR, EUR and GBP invoices
                if iso:
                    entry[fld], conf[fld], ev[fld] = iso, c * (0.6 if amb else 1.0), raw
                    if amb:
                        doubts.append({"field": fld, "message": f"'{val}' could be day/month or month/day. "
                                       f"Read as {'month first' if month_first else 'day first'}: {iso}."})
                    break

        self._tax_id(lines, kv, buyer_lines, entry, conf, ev)
        self._supplier(lines, doc, entry, conf, ev)
        self._items(lines, dc, entry, conf, ev)
        self._totals(lines, dc, entry, conf, ev)
        conf = {k: round(v, 2) for k, v in conf.items()}
        return ReadResult(entry, conf, self.name, time.perf_counter() - t0, ev, notes, {}, doc.source, doubts)

    # ------------------------------------------------------------ pieces

    def _key_values(self, lines):
        found: dict[str, list] = {}
        for li, line in enumerate(lines):
            ws = line.words
            i = 0
            while i < len(ws):
                hit = _label_at(ws, i)
                if not hit:
                    i += 1
                    continue
                fld, n = hit
                j = i + n
                vals = []
                while j < len(ws) and not _label_at(ws, j):
                    if vals and ws[j].x0 - ws[j - 1].x1 > 90:
                        break
                    vals.append(ws[j])
                    j += 1
                vals = [w for w in vals if w.text not in (":", "-", "#")]
                if vals:
                    raw = " ".join(w.text for w in ws[i:j])
                    val = " ".join(w.text for w in vals).strip(": ")
                    c = min(w.conf for w in ws[i:j]) * 0.95
                    found.setdefault(fld, []).append((val, c, raw))
                else:
                    below = self._value_below(lines, li, ws[i], ws[i + n - 1])
                    if below:
                        val, c = below
                        found.setdefault(fld, []).append((val, c * 0.9, f"{' '.join(w.text for w in ws[i:i+n])} / {val}"))
                i = j if j > i else i + 1
        return found

    @staticmethod
    def _value_below(lines, li, first, last):
        for nxt in lines[li + 1: li + 3]:
            if nxt.page != lines[li].page or nxt.y - lines[li].y > 45:
                break
            ws = [w for w in nxt.words if first.x0 - 15 <= w.x0 <= first.x0 + 160]
            if ws:
                ws = [ws[0]] + [w for k, w in enumerate(ws[1:], 1) if w.x0 - ws[k - 1].x1 < 20]
                return " ".join(w.text for w in ws), min(w.conf for w in ws)
        return None

    @staticmethod
    def _buyer_block(lines) -> set:
        idx = set()
        for i, l in enumerate(lines):
            low = l.text.lower()
            if any(low.startswith(m) or f" {m}" in low[:40] for m in BUYER_MARKERS) and l.page == 0:
                x = next((w.x0 for w in l.words if w.text.lower().startswith(BUYER_MARKERS[0].split()[0]) or
                          w.text.lower().startswith(("buyer", "billed", "ship", "customer", "sold"))), 0)
                for k in range(i, min(i + 6, len(lines))):
                    idx.add((k, x))
        return idx

    def _tax_id(self, lines, kv, buyer, entry, conf, ev):
        buyer_rows = {k for k, _ in buyer}
        for i, l in enumerate(lines):
            if i in buyer_rows and lines[i].page == 0:
                continue
            for w in l.words:
                m = GSTIN_RE.search(w.text.upper())
                if m:
                    k = l.words.index(w)
                    raw = " ".join(x.text for x in l.words[max(0, k - 1): k + 1])
                    entry["supplier_tax_id"], conf["supplier_tax_id"], ev["supplier_tax_id"] = m[1], w.conf * 0.95, raw
                    return
        for val, c, raw in kv.get("tax_id", []):
            if any(raw == lines[k].text for k in buyer_rows if k < len(lines)):
                continue
            v = normalise_tax_id(val)
            v = re.sub(r"[^A-Z0-9-]", "", v or "")
            if len(v) >= 8:
                entry["supplier_tax_id"], conf["supplier_tax_id"], ev["supplier_tax_id"] = v, c * 0.85, raw
                return

    def _supplier(self, lines, doc, entry, conf, ev):
        top = [l for l in lines if l.page == 0 and l.y < doc.pages[0].height * 0.3]
        cands = [(w, l) for l in top for w in l.words if _norm(w.text) not in TITLE_WORDS
                 and re.search(r"[A-Za-z]{2}", w.text) and w.conf >= 0.5]
        if not cands:
            return
        hmax = max(w.h for w, _ in cands)
        w0, line = max(cands, key=lambda p: p[0].h)
        ws = [w for w in line.words if w.h >= hmax * 0.6 and _norm(w.text) not in TITLE_WORDS]
        if not ws:
            return
        # keep the run of words next to the tallest word
        ws.sort(key=lambda w: w.x0)
        k = ws.index(w0) if w0 in ws else 0
        run = [ws[k]]
        for w in ws[k + 1:]:
            if w.x0 - run[-1].x1 > 40:
                break
            run.append(w)
        for w in reversed(ws[:k]):
            if run[0].x0 - w.x1 > 40:
                break
            run.insert(0, w)
        name = " ".join(w.text for w in run)
        c = min(w.conf for w in run) * 0.85
        low = name.lower()
        if any(l.text.lower().startswith("for ") and l.text.lower()[4:].strip() == low for l in lines):
            c = min(1.0, c + 0.12)
        entry["supplier_name"], conf["supplier_name"], ev["supplier_name"] = name, c, "largest text at the top of page 1"

    @staticmethod
    def _currency(lines, text, entry, conf, ev):
        codes = Counter(re.findall(r"\b(" + "|".join(CURRENCY_CODES) + r")\b", text))
        syms = Counter(ch for ch in text if ch in CURRENCY_SYMBOLS)
        if codes:
            code, n = codes.most_common(1)[0]
            entry["currency"], conf["currency"] = code, 0.95 if n > 1 else 0.85
            ev["currency"] = f"{code} printed {n} time{'s' if n > 1 else ''}"
        elif syms:
            sym, n = syms.most_common(1)[0]
            entry["currency"], conf["currency"] = CURRENCY_SYMBOLS[sym], 0.9
            ev["currency"] = f"symbol {sym} seen {n} times"
        elif GSTIN_RE.search(text.upper()) or re.search(r"\b[CSI]GST\b", text):
            entry["currency"], conf["currency"] = "INR", 0.85
            ev["currency"] = "no currency printed; GST invoice so INR assumed"

    @staticmethod
    def _amounts(line, dc):
        toks = [w for w in line.words if w.text not in CURRENCY_SYMBOLS and w.text not in CURRENCY_CODES]
        return [(w, parse_amount(w.text, dc)) for w in toks]

    def _items(self, lines, dc, entry, conf, ev):
        items, confs = [], []
        in_table, cols, prev_y = False, {}, 0.0
        for l in lines:
            low = l.text.lower()
            toks = [_norm(w.text) for w in l.words]
            if any(h in toks for h in HEADER_DESC) and ("qty" in toks or "quantity" in toks) and \
                    any(t in toks for t in ("amount", "total", "price", "rate")):
                in_table = True
                desc_w = next(w for w in l.words if _norm(w.text) in HEADER_DESC)
                code_w = next((w for w in l.words if _norm(w.text) in CODE_HEADERS or _norm(w.text).startswith(("hsn", "sac"))), None)
                qty_w = next((w for w in l.words if _norm(w.text) in ("qty", "quantity")), None)
                cols = {"desc": desc_w.x0, "code": code_w.x0 if code_w else None, "qty": qty_w.x0 if qty_w else None}
                continue
            if not in_table:
                continue
            if low.startswith(SUBTOTAL_LABELS + TOTAL_LABELS) or "continued" in low or low.startswith("sample document"):
                in_table = False
                continue
            nums = self._amounts(l, dc)
            tail = []
            for w, v in reversed(nums):
                if v is None:
                    break
                tail.insert(0, (w, v))
            if len(tail) < 3:
                if items and not tail and l.words[0].x0 >= cols["desc"] - 10 and l.y - prev_y < 30:
                    items[-1]["description"] += " " + l.text  # wrapped description
                continue
            (qw, q), (rw, r), (aw, a) = tail[-3:]
            rest = [w for w, _ in nums if w not in (qw, rw, aw)]
            code = None
            if cols.get("code") is not None:
                cw = [w for w in rest if abs(w.x0 - cols["code"]) < 45 and w.x0 > cols["desc"] + 40]
                if cw:
                    code = " ".join(w.text for w in cw)
                    rest = [w for w in rest if w not in cw]
            elif len(tail) >= 4 and re.fullmatch(r"\d{4,8}", tail[-4][0].text):
                code = tail[-4][0].text
                rest = [w for w in rest if w is not tail[-4][0]]
            rest = [w for w in rest if w.x1 > cols["desc"] - 5]  # drop the serial number column
            desc = " ".join(w.text for w in rest).strip() or None
            ok = abs(q * r - a) <= max(0.05, abs(a) * 0.005)
            c = min(w.conf for w in l.words) * (0.95 if ok else 0.55)
            items.append({"description": desc, "code": code, "quantity": q, "rate": r, "amount": a})
            confs.append(c)
            prev_y = l.y
        if items:
            entry["line_items"] = items
            conf["line_items"] = min(confs)
            ev["line_items"] = f"{len(items)} table rows"

    def _totals(self, lines, dc, entry, conf, ev):
        taxes = []
        for l in lines:
            low = l.text.lower().strip()
            nums = [(w, v) for w, v in self._amounts(l, dc) if v is not None and "%" not in w.text]
            if not nums:
                continue
            last_w, last_v = nums[-1]
            c = min(w.conf for w in l.words) * 0.95
            pct = re.search(r"(\d+(?:[.,]\d+)?)\s*%", l.text)
            words_up = [re.sub(r"[^A-Z]", "", w.text.upper()) for w in l.words]
            ttype = next((TAX_WORDS[t] for t in words_up if t in TAX_WORDS), None)
            if ttype is None and "sales tax" in low:
                ttype = "Sales tax"
            if pct and ttype and not low.startswith(TOTAL_LABELS):
                rate = float(pct[1].replace(",", "."))
                taxes.append(({"type": ttype, "rate": rate, "amount": last_v}, c, l.text))
                continue
            if low.startswith(SUBTOTAL_LABELS):
                entry["subtotal"], conf["subtotal"], ev["subtotal"] = last_v, c, l.text
            elif low.startswith(TOTAL_LABELS):
                entry["total"], conf["total"], ev["total"] = last_v, c, l.text
        if taxes:
            entry["tax_lines"] = [t for t, _, _ in taxes]
            conf["tax_lines"] = min(c for _, c, _ in taxes)
            ev["tax_lines"] = " | ".join(r for _, _, r in taxes)
