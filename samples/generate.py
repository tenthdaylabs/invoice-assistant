"""Make the sample invoices and their ground truth.

Every supplier, buyer, address, tax id and number here is invented.
Each page carries a "Sample document" line.

    python samples/generate.py

Writes samples/invoices/<id>.pdf|.jpg and samples/truth/<id>.json.
Needs reportlab, pypdfium2 and Pillow (requirements-dev.txt).
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

from PIL import Image, ImageEnhance, ImageFilter
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))
from app.parsing import gstin_check_char  # noqa: E402

OUT = ROOT / "invoices"
TRUTH = ROOT / "truth"
AS_OF = "2026-12-05"
FOOT = "Sample document. Invented supplier and buyer, made for testing. Not a real invoice."
W, H = A4


def gstin(state: str, pan: str, entity: str = "1") -> str:
    first = f"{state}{pan}{entity}Z"
    return first + gstin_check_char(first)


BUYER = {
    "name": "Sample Buyer Traders (fictional)",
    "lines": ["Plot 00, Example Industrial Area", "Hyderabad, Telangana 500000"],
    "gstin": gstin("36", "SMPLB0000B"),
}


# ---------------------------------------------------------------- number formats

def fmt_in(v: float) -> str:
    neg = v < 0
    s = f"{abs(v):.2f}"
    whole, dec = s.split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    return ("-" if neg else "") + whole + "." + dec


def fmt_us(v: float) -> str:
    return f"{v:,.2f}"


def fmt_eu(v: float) -> str:
    return f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def qty_str(q: float) -> str:
    return str(int(q)) if float(q).is_integer() else f"{q:g}"


# ---------------------------------------------------------------- invoice data

def lines_from(items):
    out = []
    for desc, code, qty, rate in items:
        out.append({"description": desc, "code": code, "quantity": qty, "rate": rate,
                    "amount": round(qty * rate, 2)})
    return out


def taxes(kind: str, subtotal: float, rate: float, wrong_rate: float | None = None):
    calc = wrong_rate if wrong_rate is not None else rate
    if kind == "intra":
        half = round(subtotal * calc / 200, 2)
        return [{"type": "CGST", "rate": rate / 2, "amount": half},
                {"type": "SGST", "rate": rate / 2, "amount": half}]
    if kind == "igst":
        return [{"type": "IGST", "rate": rate, "amount": round(subtotal * calc / 100, 2)}]
    if kind == "vat":
        return [{"type": "VAT", "rate": rate, "amount": round(subtotal * calc / 100, 2)}]
    if kind == "sales":
        return [{"type": "Sales tax", "rate": rate, "amount": round(subtotal * calc / 100, 2)}]
    raise ValueError(kind)


def build(spec: dict) -> dict:
    items = lines_from(spec["items"])
    subtotal = round(sum(i["amount"] for i in items), 2)
    tl = taxes(spec["tax_kind"], subtotal, spec["tax_rate"], spec.get("wrong_rate"))
    total = round(subtotal + sum(t["amount"] for t in tl), 2) + spec.get("total_error", 0)
    entry = {
        "supplier_name": spec["supplier"]["name"],
        "supplier_tax_id": spec["supplier"]["tax_id"],
        "invoice_number": spec.get("number"),
        "invoice_date": spec["date_iso"],
        "due_date": spec.get("due_iso"),
        "po_number": spec.get("po"),
        "currency": spec["currency"],
        "line_items": items,
        "subtotal": subtotal,
        "tax_lines": tl,
        "total": round(total, 2),
    }
    return entry


# ---------------------------------------------------------------- drawing helpers

class Pager:
    def __init__(self, path: Path, n_pages_hint: int = 1):
        self.c = canvas.Canvas(str(path), pagesize=A4, invariant=1)
        self.c.setTitle("Sample invoice (invented)")
        self.c.setAuthor("Sample generator")
        self.page = 1
        self.pages = n_pages_hint

    def footer(self):
        c = self.c
        c.setFont("Helvetica", 7)
        c.setFillGray(0.35)
        c.drawString(40, 24, FOOT)
        c.drawRightString(W - 40, 24, f"Page {self.page} of {self.pages}")
        c.setFillGray(0)

    def next_page(self):
        self.footer()
        self.c.showPage()
        self.page += 1

    def save(self):
        self.footer()
        self.c.save()


def table_rows(p: Pager, entry, cols, fmt, y, row_h=17, max_y=110, header=None, show_code=True):
    """Draw line items, breaking to a new page when needed. Returns y after the table."""
    c = p.c

    def head(y):
        c.setFont("Helvetica-Bold", 9)
        c.setLineWidth(0.6)
        c.line(40, y + 12, W - 40, y + 12)
        for name, x, align in cols:
            (c.drawRightString if align == "r" else c.drawString)(x, y, name)
        c.line(40, y - 6, W - 40, y - 6)
        return y - 22

    y = head(y)
    c.setFont("Helvetica", 9)
    for n, it in enumerate(entry["line_items"], 1):
        if y < max_y:
            c.setFont("Helvetica-Oblique", 8)
            c.drawRightString(W - 40, y + 4, "Continued on next page")
            p.next_page()
            y = H - 70
            c.setFont("Helvetica-Bold", 10)
            c.drawString(40, y + 20, f"{entry['supplier_name']}  |  Invoice {entry['invoice_number'] or ''} (continued)")
            y = head(y - 20)
            c.setFont("Helvetica", 9)
        vals = {"#": str(n), "desc": it["description"], "code": it["code"] if show_code else "",
                "qty": qty_str(it["quantity"]), "rate": fmt(it["rate"]), "amount": fmt(it["amount"])}
        for (name, x, align), key in zip(cols, header):
            (c.drawRightString if align == "r" else c.drawString)(x, y, vals[key])
        y -= row_h
    c.setLineWidth(0.6)
    c.line(40, y + 8, W - 40, y + 8)
    return y - 10


def totals_block(c, rows, y, x_label=360, x_val=W - 40, bold_last=True):
    for i, (label, val) in enumerate(rows):
        last = bold_last and i == len(rows) - 1
        c.setFont("Helvetica-Bold" if last else "Helvetica", 10 if last else 9.5)
        c.drawString(x_label, y, label)
        c.drawRightString(x_val, y, val)
        y -= 17
    return y


# ---------------------------------------------------------------- templates

def tpl_classic(path, spec, entry):
    """Indian tax invoice: label: value pairs on the right, CGST/SGST or IGST block."""
    p = Pager(path, spec.get("pages", 1))
    c = p.c
    s = spec["supplier"]
    c.setFont("Helvetica-Bold", 18)
    c.drawString(40, 790, s["name"])
    c.setFont("Helvetica", 9)
    y = 774
    for ln in s["lines"]:
        c.drawString(40, y, ln)
        y -= 12
    c.drawString(40, y, f"GSTIN: {s['tax_id']}")
    c.setFont("Helvetica-Bold", 14)
    c.drawRightString(W - 40, 790, spec.get("title", "TAX INVOICE"))
    c.setFont("Helvetica", 9.5)
    y = 768
    kv = []
    if entry["invoice_number"]:
        kv.append(("Invoice No:", entry["invoice_number"]))
    kv.append(("Invoice Date:", spec["date_text"]))
    if spec.get("due_text"):
        kv.append(("Due Date:", spec["due_text"]))
    if entry["po_number"]:
        kv.append(("PO No:", entry["po_number"]))
    for k, v in kv:
        c.drawString(380, y, k)
        c.drawRightString(W - 40, y, v)
        y -= 14
    c.setFont("Helvetica-Bold", 9.5)
    c.drawString(40, 690, "Bill to")
    c.setFont("Helvetica", 9)
    c.drawString(40, 676, BUYER["name"])
    c.drawString(40, 664, BUYER["lines"][0])
    c.drawString(40, 652, BUYER["lines"][1])
    c.drawString(40, 640, f"GSTIN: {BUYER['gstin']}")
    c.drawString(380, 676, "Place of supply: Telangana (36)")
    c.drawString(380, 664, "Amounts in INR")
    cols = [("#", 44, "l"), ("Description", 64, "l"), ("HSN/SAC", 300, "l"),
            ("Qty", 380, "r"), ("Rate", 460, "r"), ("Amount", W - 40, "r")]
    y = table_rows(p, entry, cols, fmt_in, 600, header=["#", "desc", "code", "qty", "rate", "amount"])
    if y < 200:
        p.next_page()
        y = H - 80
    rows = [("Taxable value", fmt_in(entry["subtotal"]))]
    for t in entry["tax_lines"]:
        rows.append((f"{t['type']} @ {t['rate']:g}%", fmt_in(t["amount"])))
    rows.append(("Total", fmt_in(entry["total"])))
    y = totals_block(c, rows, y)
    c.setFont("Helvetica-Oblique", 8.5)
    c.drawString(40, y - 6, "Amount in words: " + spec.get("words", "as per total above") + ".")
    c.setFont("Helvetica", 8.5)
    c.drawString(40, y - 24, "Bank: Example Bank, A/c 000000000000, IFSC EXMP0000000 (invented)")
    c.drawRightString(W - 40, y - 60, f"For {s['name']}")
    c.drawRightString(W - 40, y - 72, "Authorised signatory")
    if spec.get("stamp"):
        c.saveState()
        c.setFont("Helvetica-Bold", 30)
        c.setFillGray(0.82)
        c.translate(300, 420)
        c.rotate(25)
        c.drawCentredString(0, 0, spec["stamp"])
        c.restoreState()
    p.save()


def tpl_boxes(path, spec, entry):
    """Modern layout: labels above values in a row of boxes."""
    p = Pager(path, spec.get("pages", 1))
    c = p.c
    s = spec["supplier"]
    c.setFont("Helvetica-Bold", 26)
    c.drawString(40, 785, "INVOICE")
    c.setFont("Helvetica-Bold", 13)
    c.drawRightString(W - 40, 792, s["name"])
    c.setFont("Helvetica", 8.5)
    y = 778
    for ln in s["lines"] + [f"GSTIN {s['tax_id']}"]:
        c.drawRightString(W - 40, y, ln)
        y -= 11
    labels = [("INVOICE NUMBER", entry["invoice_number"] or ""), ("INVOICE DATE", spec["date_text"]),
              ("DUE DATE", spec.get("due_text", "")), ("PURCHASE ORDER", entry["po_number"] or "")]
    x = 40
    bw = (W - 80) / 4
    c.setLineWidth(0.5)
    for lab, val in labels:
        c.rect(x, 690, bw - 8, 36)
        c.setFont("Helvetica", 7)
        c.drawString(x + 6, 714, lab)
        c.setFont("Helvetica-Bold", 10)
        c.drawString(x + 6, 698, val)
        x += bw
    c.setFont("Helvetica", 7)
    c.drawString(40, 662, "BILLED TO")
    c.setFont("Helvetica", 9)
    c.drawString(40, 649, BUYER["name"])
    c.drawString(40, 637, BUYER["lines"][1])
    c.drawString(40, 625, f"GSTIN {BUYER['gstin']}")
    cols = [("Item", 44, "l"), ("SAC/HSN", 300, "l"), ("Qty", 370, "r"), ("Unit price", 460, "r"), ("Amount", W - 40, "r")]
    y = table_rows(p, entry, cols, fmt_in, 585, header=["desc", "code", "qty", "rate", "amount"])
    rows = [("Subtotal", fmt_in(entry["subtotal"]))]
    for t in entry["tax_lines"]:
        rows.append((f"{t['type']} {t['rate']:g}%", fmt_in(t["amount"])))
    rows.append(("Total due (INR)", fmt_in(entry["total"])))
    y = totals_block(c, rows, y)
    c.setFont("Helvetica", 8.5)
    c.drawString(40, y - 10, "Thank you for your business. Payment by bank transfer only.")
    p.save()


def tpl_bill(path, spec, entry):
    """Indian bill style: 'Bill No. ... Dated ...' on one line, Particulars table, Grand Total."""
    p = Pager(path, spec.get("pages", 1))
    c = p.c
    s = spec["supplier"]
    c.setFont("Helvetica-Bold", 16)
    c.drawCentredString(W / 2, 795, s["name"].upper())
    c.setFont("Helvetica", 8.5)
    c.drawCentredString(W / 2, 781, ", ".join(s["lines"]))
    c.drawCentredString(W / 2, 769, f"GSTIN: {s['tax_id']}")
    c.setFont("Helvetica-Bold", 11)
    c.drawCentredString(W / 2, 748, "TAX INVOICE")
    c.setLineWidth(0.6)
    c.line(40, 740, W - 40, 740)
    c.setFont("Helvetica", 9.5)
    if entry["invoice_number"]:
        c.drawString(40, 724, f"Bill No.: {entry['invoice_number']}")
    c.drawString(330, 724, f"Dated: {spec['date_text']}")
    if entry["po_number"]:
        c.drawString(40, 710, f"Your Order Ref: {entry['po_number']}")
    if spec.get("due_text"):
        c.drawString(330, 710, f"Payment due by: {spec['due_text']}")
    c.drawString(40, 690, "Buyer: " + BUYER["name"])
    c.drawString(40, 678, "GSTIN: " + BUYER["gstin"])
    cols = [("S.No", 44, "l"), ("Particulars", 74, "l"), ("SAC Code", 300, "l"), ("Qty", 370, "r"),
            ("Rate", 460, "r"), ("Amount", W - 40, "r")]
    y = table_rows(p, entry, cols, fmt_in, 645, header=["#", "desc", "code", "qty", "rate", "amount"])
    rows = [("Taxable Amount", fmt_in(entry["subtotal"]))]
    for t in entry["tax_lines"]:
        rows.append((f"Add: {t['type']} {t['rate']:g}%", fmt_in(t["amount"])))
    rows.append(("Grand Total", fmt_in(entry["total"])))
    totals_block(c, rows, y)
    p.save()


def tpl_western(path, spec, entry):
    """UK / US / EU style with VAT or sales tax."""
    p = Pager(path, spec.get("pages", 1))
    c = p.c
    s = spec["supplier"]
    fmt = {"us": fmt_us, "eu": fmt_eu}[spec.get("numfmt", "us")]
    sym = {"USD": "$", "GBP": "£", "EUR": "€"}[entry["currency"]]

    def money(v):
        return f"{fmt(v)} {sym}" if spec.get("numfmt") == "eu" else f"{sym}{fmt(v)}"

    c.setFont("Helvetica-Bold", 16)
    c.drawString(40, 790, s["name"])
    c.setFont("Helvetica", 9)
    y = 775
    for ln in s["lines"]:
        c.drawString(40, y, ln)
        y -= 12
    c.drawString(40, y, f"{s['tax_label']}: {s['tax_id_print']}")
    c.setFont("Helvetica", 22)
    c.drawRightString(W - 40, 788, "Invoice")
    c.setFont("Helvetica", 9.5)
    y = 762
    kv = [("Invoice #", entry["invoice_number"]), ("Date", spec["date_text"])]
    if spec.get("due_text"):
        kv.append(("Due date", spec["due_text"]))
    if entry["po_number"]:
        kv.append(("Order ref", entry["po_number"]))
    for k, v in kv:
        c.drawString(390, y, k)
        c.drawRightString(W - 40, y, v)
        y -= 14
    c.setFont("Helvetica-Bold", 9.5)
    c.drawString(40, 680, "Bill to")
    c.setFont("Helvetica", 9)
    c.drawString(40, 667, BUYER["name"])
    c.drawString(40, 655, BUYER["lines"][1] + ", India")
    cols = [("Description", 44, "l"), ("Code", 290, "l"), ("Qty", 370, "r"), ("Unit price", 460, "r"), ("Total", W - 40, "r")]
    y = table_rows(p, entry, cols, lambda v: money(v), 620, header=["desc", "code", "qty", "rate", "amount"])
    rows = [("Subtotal", money(entry["subtotal"]))]
    for t in entry["tax_lines"]:
        rows.append((f"{t['type']} ({t['rate']:g}%)", money(t["amount"])))
    rows.append((spec.get("total_label", "Total due"), money(entry["total"])))
    y = totals_block(c, rows, y, x_label=350)
    c.setFont("Helvetica", 8.5)
    c.drawString(40, y - 10, f"All amounts in {entry['currency']}. Payment terms: {spec.get('terms', '30 days')}.")
    p.save()


def tpl_plain(path, spec, entry):
    """A layout the reading rules were NOT tuned on: different labels and wording."""
    p = Pager(path, spec.get("pages", 1))
    c = p.c
    s = spec["supplier"]
    c.setFont("Times-Bold", 15)
    c.drawString(50, 792, s["name"])
    c.setFont("Times-Roman", 9.5)
    c.drawString(50, 778, " | ".join(s["lines"]) + f" | GST Reg. {s['tax_id']}")
    c.setFont("Times-Bold", 12)
    c.drawString(50, 745, "Statement of charges")
    c.setFont("Times-Roman", 10)
    c.drawString(50, 728, f"Document no. {entry['invoice_number']}")
    c.drawString(230, 728, f"Issued on {spec['date_text']}")
    c.drawString(400, 728, f"Pay by {spec['due_text']}")
    c.drawString(50, 714, f"Client PO {entry['po_number']}")
    c.drawString(50, 690, "Client: " + BUYER["name"] + ", GST Reg. " + BUYER["gstin"])
    cols = [("Service", 54, "l"), ("Code", 300, "l"), ("Units", 370, "r"), ("Price", 460, "r"), ("Line total", W - 50, "r")]
    y = table_rows(p, entry, cols, fmt_in, 655, header=["desc", "code", "qty", "rate", "amount"])
    rows = [("Net", fmt_in(entry["subtotal"]))]
    for t in entry["tax_lines"]:
        rows.append((f"{t['type']} at {t['rate']:g} %", fmt_in(t["amount"])))
    rows.append(("Amount payable", fmt_in(entry["total"])))
    totals_block(c, rows, y, x_val=W - 50)
    p.save()


TEMPLATES = {"plain": tpl_plain, "classic": tpl_classic, "boxes": tpl_boxes, "bill": tpl_bill, "western": tpl_western}


# ---------------------------------------------------------------- image degradations

def rasterise(pdf: Path, scale: float) -> list[Image.Image]:
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(str(pdf))
    imgs = [doc[i].render(scale=scale).to_pil().convert("RGB") for i in range(len(doc))]
    doc.close()
    return imgs


def make_scan(pdf: Path, rng: random.Random):
    """Grey, slightly skewed, noisy page saved as an image-only PDF."""
    import numpy as np
    img = rasterise(pdf, 200 / 72)[0].convert("L")
    img = img.rotate(-1.3, resample=Image.BICUBIC, expand=False, fillcolor=255)
    a = np.asarray(img, dtype=np.float32)
    nr = np.random.default_rng(rng.randint(0, 10_000))
    a = a * 0.78 + 30 + nr.normal(0, 9, a.shape)          # grey paper, toner noise
    a += np.linspace(0, 14, a.shape[1])[None, :]           # uneven scanner light
    img = Image.fromarray(np.clip(a, 0, 255).astype("uint8")).filter(ImageFilter.GaussianBlur(0.5))
    img.save(pdf, "PDF", resolution=200.0)


def make_photo(pdf: Path, out: Path):
    """Low resolution phone photo style JPEG: small, warm, soft, uneven light."""
    img = rasterise(pdf, 1.2)[0]  # about 715 x 1010 px
    img = img.rotate(0.8, resample=Image.BICUBIC, expand=True, fillcolor=(120, 110, 95))
    w, h = img.size
    shade = Image.linear_gradient("L").resize((w, h)).point(lambda v: 255 - v // 5)
    warm = Image.new("RGB", (w, h), (255, 244, 225))
    img = Image.composite(img, Image.new("RGB", (w, h), (205, 195, 180)), shade)
    img = Image.blend(img, warm, 0.12).filter(ImageFilter.GaussianBlur(0.7))
    img.save(out, "JPEG", quality=55)
    pdf.unlink()


# ---------------------------------------------------------------- the sample set

def specs() -> list[dict]:
    S = {
        "bluegrain": {"name": "Bluegrain Office Supplies", "tax_id": gstin("36", "BLGRN4821K"),
                      "lines": ["12 Imaginary Lane, Sample Nagar", "Hyderabad, Telangana 500000"]},
        "neem": {"name": "Neem Tree Logistics", "tax_id": gstin("29", "NEMTL5530Q"),
                 "lines": ["Unit 4, Fictional Freight Park", "Bengaluru, Karnataka 560000"]},
        "copper": {"name": "Copperkettle IT Services", "tax_id": gstin("36", "CPKTL7712H"),
                   "lines": ["3rd Floor, Example Tower", "Hyderabad 500000"]},
        "ninefold": {"name": "Ninefold Packaging", "tax_id": gstin("27", "NNFLD3349P"),
                     "lines": ["Gala 9, Pretend Estate", "Pune, Maharashtra 411000"]},
        "brightloom": {"name": "Brightloom Textiles", "tax_id": gstin("36", "BRLMT2208C"),
                       "lines": ["Shed 21, Imaginary Mills Road", "Warangal, Telangana 506000"]},
        "riverbend": {"name": "Riverbend Hardware Mart", "tax_id": gstin("36", "RVBND9031M"),
                      "lines": ["Shop 5, Example Market", "Secunderabad 500000"]},
        "saffron": {"name": "Saffron Desk Furniture", "tax_id": gstin("36", "SFRND6604L"),
                    "lines": ["Plot 77, Make-believe Layout", "Hyderabad 500000"]},
        "lakeside": {"name": "Lakeside Print House", "tax_id": gstin("36", "LKSDP1190T"),
                     "lines": ["8 Pretend Street", "Hyderabad 500000"]},
        "tamarind": {"name": "Tamarind Catering Co", "tax_id": gstin("36", "TMRND4476F"),
                     "lines": ["Kitchen 2, Invented Food Court", "Hyderabad 500000"]},
        "coral": {"name": "Coralreef Cleaning Services", "tax_id": "36CRLRF5521D1ZY",  # check digit deliberately wrong (should be X),
                  "lines": ["Office 11, Fable Complex", "Hyderabad 500000"]},
        "hilltop": {"name": "Hilltop Electricals", "tax_id": gstin("36", "HLTPE8810R"),
                    "lines": ["14 Storybook Road", "Hyderabad 500000"]},
        "maple": {"name": "Maple & Moss Print Co", "tax_id": "84-1234567", "tax_id_print": "84-1234567",
                  "tax_label": "EIN", "lines": ["400 Example Avenue, Suite 0", "Austin, TX 78700, USA"]},
        "klein": {"name": "Kleinhaus Werkzeug GmbH", "tax_id": "DE123456789", "tax_id_print": "DE123456789",
                  "tax_label": "VAT No", "lines": ["Musterstrasse 1", "10000 Berlin, Germany"]},
        "quiet": {"name": "Quietwater Software Ltd", "tax_id": "GB123456789", "tax_id_print": "GB 123 4567 89",
                  "tax_label": "VAT No", "lines": ["Unit 0, Pretend Business Park", "Leeds LS0 0AA, United Kingdom"]},
    }
    S["pebble"] = {"name": "Pebblestone Pest Control", "tax_id": gstin("29", "PBLST3378N"),
                    "lines": ["22 Example Cross Road", "Mysuru 570000"]}
    S["sunflower"] = {"name": "Sunflower Office Plants", "tax_id": gstin("36", "SNFLW6612J"),
                      "lines": ["Nursery 3, Pretend Gardens", "Hyderabad 500000"]}
    pest = [("Quarterly pest control visit", "998531", 1, 4200.0), ("Termite treatment per sq ft", "998531", 800, 3.5)]
    plants = [("Potted areca palm, large", "0602", 6, 850.0), ("Snake plant, medium", "0602", 10, 320.0),
              ("Monthly plant care", "998133", 1, 1500.0)]
    stationery = [("A4 copier paper 75 gsm, ream", "4802", 40, 245.0), ("Spiral notebook 200 pages", "4820", 60, 68.0),
                  ("Gel pen blue, box of 10", "9608", 25, 120.0), ("Envelope 9x12 brown, pack of 50", "4817", 10, 310.0)]
    freight = [("Road freight Hyderabad to Bengaluru, 1 ton", "996511", 3, 14500.0),
               ("Loading and unloading charges", "996719", 3, 1800.0), ("Transit insurance", "997136", 1, 950.0)]
    it_services = [("Laptop repair and servicing", "998713", 6, 1250.0), ("Network cabling per point", "995461", 14, 650.0),
                   ("Wi-Fi access point setup", "998315", 4, 1500.0), ("Antivirus licence renewal, 1 year", "997331", 20, 499.0),
                   ("Printer maintenance visit", "998713", 2, 900.0), ("Data backup setup", "998315", 1, 3500.0),
                   ("On-site support hours", "998316", 12, 800.0), ("Old hardware disposal", "999423", 1, 1200.0)]
    boxes = [(f"Corrugated box {s}, 5 ply", "4819", q, r) for s, q, r in [
        ("12x10x8 in", 500, 18.5), ("14x12x10 in", 400, 24.0), ("16x12x12 in", 300, 29.0), ("18x14x12 in", 250, 34.5),
        ("20x16x14 in", 200, 41.0), ("24x18x18 in", 120, 56.0)]]
    boxes += [("Bubble wrap roll 1m x 50m", "3920", 30, 640.0), ("BOPP tape 2 in, brown", "3919", 240, 32.0),
              ("BOPP tape 2 in, clear", "3919", 240, 32.0), ("Fragile label roll", "4821", 40, 95.0),
              ("Stretch film 18 in", "3920", 60, 410.0), ("Paper void fill, 10 kg", "4808", 25, 380.0),
              ("Pallet wrap 20 in", "3920", 40, 455.0), ("Edge protector 1 m", "4823", 300, 14.0),
              ("Kraft paper roll 36 in", "4804", 12, 1150.0), ("Strapping roll 12 mm", "3920", 20, 720.0),
              ("Strapping seals, box of 1000", "7326", 5, 640.0), ("Box cutter", "8211", 30, 85.0),
              ("Shipping label A6, 500", "4821", 20, 450.0), ("Mailer bag 10x14 in, 100", "3923", 40, 380.0),
              ("Mailer bag 12x16 in, 100", "3923", 40, 450.0), ("Air pillow film roll", "3920", 6, 2400.0),
              ("Desiccant sachet, 500", "3824", 8, 520.0), ("Carton sealer machine", "8422", 1, 6800.0),
              ("Thermal label printer ribbon", "9612", 10, 340.0), ("Pallet, heat treated", "4415", 15, 950.0),
              ("Corner board 2 in", "4823", 200, 11.0), ("Tamper evident tape", "3919", 50, 145.0)]
    fabric = [("Cotton poplin fabric, white", "5208", 120, 145.0), ("Rayon print fabric", "5408", 80, 165.0),
              ("Polyester lining", "5407", 150, 72.0)]
    hardware = [("PVC pipe 1 in, 3 m", "3917", 20, 260.0), ("Ball valve 1 in", "8481", 10, 340.0),
                ("Teflon tape", "3919", 30, 15.0)]
    furniture = [("Office chair, mesh back", "9401", 8, 5400.0), ("Work desk 4 ft", "9403", 4, 7800.0),
                 ("Storage cabinet, steel", "9403", 2, 9200.0)]
    printing = [("Visiting cards, 2 names, 500 each", "998912", 2, 650.0), ("Brochure A4 tri-fold", "998912", 1000, 6.5),
                ("Standee 6x3 ft", "998912", 2, 1450.0)]
    catering = [("Working lunch, veg", "996334", 45, 220.0), ("Tea and snacks", "996334", 90, 60.0),
                ("Bottled water 1 l", "996334", 60, 25.0)]
    cleaning = [("Office deep cleaning, 2000 sq ft", "998533", 1, 6500.0), ("Washroom sanitisation", "998533", 4, 900.0),
                ("Carpet shampoo per sq ft", "998533", 600, 6.0)]
    electrical = [("LED panel light 18 W", "9405", 24, 420.0), ("MCB 32 A double pole", "8536", 6, 380.0),
                  ("Copper wire 2.5 sq mm, 90 m coil", "8544", 3, 2950.0)]
    us_items = [("Business cards, 500 count", "BC-500", 4, 38.0), ("Trade show banner 33x80 in", "BN-3380", 2, 145.0),
                ("Flyers 8.5x11 in, 1000 count", "FL-1000", 3, 96.5)]
    de_items = [("Drehmomentschluessel torque wrench 1/2 in", "WZ-2201", 4, 189.9),
                ("Steckschluesselsatz socket set 94 pc", "WZ-1094", 2, 249.0), ("Werkzeugkoffer tool case", "WZ-0400", 3, 79.5)]
    uk_items = [("Helpdesk software licence, annual", "HD-ANN", 12, 145.0), ("Onboarding workshop, half day", "SV-ONB", 1, 650.0),
                ("Extra storage 100 GB, annual", "ST-100", 3, 48.0)]

    return [
        dict(id="inv01", tpl="classic", supplier=S["bluegrain"], number="BOS/26-27/0412", date_text="03/11/2026",
             date_iso="2026-11-03", due_text="03/12/2026", due_iso="2026-12-03", po="PO-7781", currency="INR",
             tax_kind="intra", tax_rate=18, items=stationery, tags=["clean"], note="Clean text PDF, CGST and SGST."),
        dict(id="inv02", tpl="boxes", supplier=S["neem"], number="NTL-2611-0087", date_text="2026-11-07", date_iso="2026-11-07",
             due_text="2026-11-22", due_iso="2026-11-22", po="PO-7790", currency="INR", tax_kind="igst", tax_rate=18,
             items=freight, tags=["clean", "labels above values"], note="Clean text PDF, IGST, labels sit above the values."),
        dict(id="inv03", tpl="bill", supplier=S["copper"], number="CKIT/1187", date_text="05-Nov-2026", date_iso="2026-11-05",
             due_text="20-Nov-2026", due_iso="2026-11-20", po="SR-2041", currency="INR", tax_kind="intra", tax_rate=18,
             items=it_services, tags=["clean", "services"], note="Clean text PDF, services with SAC codes, 8 lines."),
        dict(id="inv04", tpl="classic", supplier=S["ninefold"], number="NFP/2026/3318", date_text="09/11/2026",
             date_iso="2026-11-09", due_text="09/12/2026", due_iso="2026-12-09", po="PO-7802", currency="INR",
             tax_kind="igst", tax_rate=12, items=boxes, pages=2, tags=["two pages"], note="Two page invoice, 28 lines."),
        dict(id="inv05", tpl="classic", supplier=S["brightloom"], number="BLT-0931", date_text="12/11/2026",
             date_iso="2026-11-12", due_text="27/11/2026", due_iso="2026-11-27", po="PO-7811", currency="INR",
             tax_kind="intra", tax_rate=5, items=fabric, degrade="scan", tags=["scanned", "skewed", "no text layer"],
             note="Scanned page, grey, skewed 1.3 degrees, image only PDF."),
        dict(id="inv06", tpl="boxes", supplier=S["riverbend"], number="RHM-55120", date_text="14/11/2026",
             date_iso="2026-11-14", due_text="14/12/2026", due_iso="2026-12-14", po="PO-7815", currency="INR",
             tax_kind="intra", tax_rate=18, items=hardware, degrade="photo", tags=["photo", "low resolution"],
             note="Low resolution phone photo, JPEG, about 720 x 1020 px."),
        dict(id="inv07", tpl="classic", supplier=S["saffron"], number="SDF/0219", date_text="15/11/2026",
             date_iso="2026-11-15", due_text="30/11/2026", due_iso="2026-11-30", po="PO-7820", currency="INR",
             tax_kind="intra", tax_rate=18, items=furniture, total_error=1000.0, tags=["totals do not add up"],
             expect_flags=["total_matches"], note="Printed total is 1,000 more than subtotal plus tax."),
        dict(id="inv08", tpl="bill", supplier=S["lakeside"], number=None, date_text="16-Nov-2026", date_iso="2026-11-16",
             due_text="01-Dec-2026", due_iso="2026-12-01", po="PO-7824", currency="INR", tax_kind="intra", tax_rate=18,
             items=printing, tags=["missing invoice number"], expect_flags=["required_fields"],
             note="The bill has no invoice number at all."),
        dict(id="inv09", tpl="classic", supplier=S["tamarind"], number="TCC-881", date_text="5th Nov. 2026",
             date_iso="2026-11-05", due_text="20.11.26", due_iso="2026-11-20", po="PO-7827", currency="INR",
             tax_kind="intra", tax_rate=5, items=catering, tags=["unusual dates"],
             note="Dates written as '5th Nov. 2026' and '20.11.26'."),
        dict(id="inv10", tpl="western", supplier=S["maple"], number="MM-20931", date_text="Nov 12, 2026",
             date_iso="2026-11-12", due_text="12/02/2026", due_iso="2026-12-02", po="PO-7833", currency="USD",
             tax_kind="sales", tax_rate=8.25, items=us_items, total_label="Balance due", tags=["foreign currency", "US date"],
             expect_flags=["date_order_ambiguous"], note="USD, sales tax, due date 12/02/2026 in month/day order."),
        dict(id="inv11", tpl="western", supplier=S["klein"], number="RE-2026-1144", date_text="18.11.2026",
             date_iso="2026-11-18", due_text="02.12.2026", due_iso="2026-12-02", po="PO-7840", currency="EUR",
             tax_kind="vat", tax_rate=19, items=de_items, numfmt="eu", total_label="Total", tags=["foreign currency", "comma decimals"],
             note="EUR with 1.234,56 number format and 19% VAT."),
        dict(id="inv12", tpl="classic", supplier=S["bluegrain"], number="BOS/26-27/0412", date_text="03/11/2026",
             date_iso="2026-11-03", due_text="03/12/2026", due_iso="2026-12-03", po="PO-7781", currency="INR",
             tax_kind="intra", tax_rate=18, items=stationery, stamp="DUPLICATE COPY", tags=["duplicate"],
             expect_flags=["duplicate"], note="Same supplier and invoice number as inv01, sent again."),
        dict(id="inv13", tpl="western", supplier=S["quiet"], number="QW-INV-0712", date_text="28 November 2026",
             date_iso="2026-11-28", due_text="28 December 2026", due_iso="2026-12-28", po=None, currency="GBP",
             tax_kind="vat", tax_rate=20, items=uk_items, total_label="Total due", tags=["foreign currency", "no PO"],
             note="GBP with 20% VAT, VAT number printed with spaces, no PO."),
        dict(id="inv14", tpl="boxes", supplier=S["coral"], number="CRC-4410", date_text="20/11/2026", date_iso="2026-11-20",
             due_text="10/11/2026", due_iso="2026-11-10", po="PO-7851", currency="INR", tax_kind="intra", tax_rate=18,
             items=cleaning, tags=["bad tax id", "due before invoice date"], expect_flags=["tax_id_format", "date_sanity"],
             note="GSTIN check digit is wrong and the due date is before the invoice date."),
        dict(id="inv15", tpl="classic", supplier=S["hilltop"], number="HE/26/1502", date_text="22/11/2026",
             date_iso="2026-11-22", due_text="07/12/2026", due_iso="2026-12-07", po="PO-7856", currency="INR",
             tax_kind="intra", tax_rate=18, wrong_rate=12, items=electrical, tags=["tax maths wrong"],
             expect_flags=["tax_maths"], note="Says 9% CGST and SGST but the amounts are worked out at 6%."),
        dict(id="inv16", tpl="plain", supplier=S["pebble"], number="PS-3021", date_text="24 Nov 2026",
             date_iso="2026-11-24", due_text="09 Dec 2026", due_iso="2026-12-09", po="PO-7860", currency="INR",
             tax_kind="igst", tax_rate=18, items=pest, tags=["layout not tuned for"],
             note="A layout the rules were not written for: 'Document no.', 'Issued on', 'Net', 'Amount payable'."),
        dict(id="inv17", tpl="plain", supplier=S["sunflower"], number="SF/26/77", date_text="25 Nov 2026",
             date_iso="2026-11-25", due_text="10 Dec 2026", due_iso="2026-12-10", po="PO-7862", currency="INR",
             tax_kind="intra", tax_rate=12, items=plants, tags=["layout not tuned for"],
             note="Same untuned layout, CGST and SGST."),
    ]


def main():
    OUT.mkdir(exist_ok=True)
    TRUTH.mkdir(exist_ok=True)
    rng = random.Random(7)
    for spec in specs():
        entry = build(spec)
        pdf = OUT / f"{spec['id']}.pdf"
        TEMPLATES[spec["tpl"]](pdf, spec, entry)
        fname = pdf.name
        if spec.get("degrade") == "scan":
            make_scan(pdf, rng)
        elif spec.get("degrade") == "photo":
            jpg = OUT / f"{spec['id']}.jpg"
            make_photo(pdf, jpg)
            fname = jpg.name
        truth = {"id": spec["id"], "file": fname, "note": spec["note"], "tags": spec.get("tags", []),
                 "expect_flags": spec.get("expect_flags", []), "as_of": AS_OF, "entry": entry}
        (TRUTH / f"{spec['id']}.json").write_text(json.dumps(truth, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(spec["id"], fname)


if __name__ == "__main__":
    main()
