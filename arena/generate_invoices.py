"""Synthetic invoice/receipt generator with exact ground truth.

Every document is generated from a random seed, rendered to PDF with reportlab,
and optionally degraded into a "scanned" PDF or a phone-style image. The ground
truth JSON is written next to the input so grading is exact.

Usage:
    python -m arena.generate_invoices --out DIR --count N --seed S
"""
from __future__ import annotations

import argparse
import json
import random
import shutil
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from PIL import Image, ImageFilter
from pdf2image import convert_from_path
from reportlab.lib.pagesizes import A4, LETTER
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

# ---------------------------------------------------------------- vocab

ADJ = ["Northwind", "Blue Heron", "Silverline", "Oakridge", "Harbour", "Redkite", "Brightwater",
       "Granite", "Kestrel", "Meridian", "Larkspur", "Copperfield", "Ashdown", "Fernhill", "Saltmarsh",
       "Ironbridge", "Willowbrook", "Highgate", "Starling", "Lumen"]
NOUN = {
    "software": ["Analytics", "Cloud Systems", "Digital", "Software", "Data Labs", "Web Studio"],
    "trade": ["Joinery", "Electrical", "Plumbing & Heating", "Roofing", "Builders", "Landscapes"],
    "office": ["Office Supplies", "Print Co", "Stationers", "Workspace", "Paper Mill"],
    "cafe": ["Coffee House", "Bakery", "Kitchen", "Deli", "Espresso Bar", "Café"],
    "consulting": ["Consulting", "Advisory", "Partners", "Associates", "Legal", "Accountants"],
}
SUFFIX = {"GBP": ["Ltd", "Limited", "LLP", ""], "USD": ["LLC", "Inc.", "Co.", ""],
          "EUR": ["GmbH", "SARL", "B.V.", "S.L.", ""]}
ITEMS = {
    "software": [("Annual SaaS licence - Pro tier", 400, 4000), ("Implementation services (hours)", 60, 150),
                 ("API usage overage", 20, 400), ("Data migration", 300, 2500), ("Support plan - monthly", 50, 600),
                 ("User seats", 8, 40), ("Custom dashboard build", 500, 3000)],
    "trade": [("Labour (hours)", 25, 65), ("Copper pipe 15mm (3m)", 8, 25), ("Oak skirting board 2.4m", 12, 40),
              ("Consumer unit replacement", 250, 600), ("Call-out charge", 40, 95), ("Skip hire", 180, 320),
              ("Timber decking boards", 15, 45), ("Waste disposal", 30, 120)],
    "office": [("A4 copier paper (box of 5 reams)", 18, 35), ("Black toner cartridge", 45, 140),
               ("Ballpoint pens (pack of 50)", 6, 15), ("Lever arch files", 2, 6), ("Desk organiser", 9, 30),
               ("Printed business cards (500)", 25, 80), ("Whiteboard markers", 4, 12)],
    "cafe": [("Flat White", 2.8, 4.2), ("Oat Latte", 3.1, 4.6), ("Croissant", 2.2, 3.8), ("Avocado Toast", 7, 11),
             ("Sparkling Water", 1.8, 3.2), ("Chocolate Brownie", 2.5, 4), ("Breakfast Bap", 5, 8.5),
             ("Pot of Tea", 2.4, 3.6)],
    "consulting": [("Advisory services - November", 800, 6000), ("Strategy workshop (half day)", 600, 2400),
                   ("Senior consultant (days)", 450, 1200), ("Expenses - travel", 40, 600),
                   ("Report preparation", 300, 2000), ("Compliance review", 900, 4500)],
}
STREETS = ["High Street", "Station Road", "Mill Lane", "Church Street", "Market Square", "Park Avenue",
           "Queen Street", "King's Road", "Harbour Way", "Elm Grove"]
CITIES = {"GBP": [("Peterborough", "PE1 1AB"), ("Leeds", "LS1 4DY"), ("Bristol", "BS1 5TR"), ("Glasgow", "G2 3BZ")],
          "USD": [("Austin, TX", "78701"), ("Portland, OR", "97205"), ("Denver, CO", "80202"), ("Boston, MA", "02108")],
          "EUR": [("Berlin", "10115"), ("Lyon", "69002"), ("Rotterdam", "3011"), ("Valencia", "46001")]}
CUSTOMERS = ["Bright Ascension Ltd", "Acme Holdings", "Greenfield Primary School", "Tamsin Okafor",
             "Harper & Lowe Solicitors", "Polaris Robotics", "City Dental Practice", "Juniper Events"]
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December"]
SYMBOL = {"GBP": "£", "USD": "$", "EUR": "€"}
TAX_RATES = {"GBP": [0.20, 0.20, 0.0, 0.05], "USD": [0.0825, 0.0625, 0.07, 0.0], "EUR": [0.19, 0.20, 0.21, 0.10]}


# ---------------------------------------------------------------- model

@dataclass
class Line:
    description: str
    quantity: float
    unit_price: float

    @property
    def amount(self) -> float:
        return round(self.quantity * self.unit_price, 2)


@dataclass
class Doc:
    kind: str  # invoice | receipt
    template: str
    vendor_name: str
    vendor_address: list[str]
    customer: str
    document_number: str | None
    issue_date: date
    due_date: date | None
    currency: str
    tax_rate: float
    tax_inclusive: bool
    lines: list[Line] = field(default_factory=list)
    number_style: str = "uk"   # uk: 1,234.50   eu: 1.234,50
    date_style: str = "iso"

    @property
    def gross_lines(self) -> float:
        return round(sum(l.amount for l in self.lines), 2)

    @property
    def tax(self) -> float:
        if self.tax_inclusive:
            return round(self.gross_lines - self.gross_lines / (1 + self.tax_rate), 2)
        return round(self.gross_lines * self.tax_rate, 2)

    @property
    def subtotal(self) -> float:
        return round(self.gross_lines - self.tax, 2) if self.tax_inclusive else self.gross_lines

    @property
    def total(self) -> float:
        return self.gross_lines if self.tax_inclusive else round(self.subtotal + self.tax, 2)

    def truth(self) -> dict:
        return {
            "vendor_name": self.vendor_name,
            "document_number": self.document_number,
            "issue_date": self.issue_date.isoformat(),
            "due_date": self.due_date.isoformat() if self.due_date else None,
            "currency": self.currency,
            "subtotal": self.subtotal,
            "tax": self.tax,
            "total": self.total,
            "line_items": [{"description": l.description, "quantity": l.quantity,
                            "unit_price": l.unit_price, "amount": l.amount} for l in self.lines],
        }


# ---------------------------------------------------------------- formatting

def money(x: float, doc: Doc, symbol: bool = False) -> str:
    s = f"{abs(x):,.2f}"
    if doc.number_style == "eu":
        s = s.replace(",", "X").replace(".", ",").replace("X", ".")
    if x < 0:
        s = "-" + s
    if symbol:
        sym = SYMBOL[doc.currency]
        return f"{s} {sym}" if doc.number_style == "eu" else f"{sym}{s}"
    return s


def qty(q: float) -> str:
    return f"{q:g}"


def fmt_date(d: date, style: str) -> str:
    return {
        "iso": d.isoformat(),
        "uk": d.strftime("%d/%m/%Y"),
        "us": d.strftime("%m/%d/%Y"),
        "eu_dot": d.strftime("%d.%m.%Y"),
        "long_uk": f"{d.day} {MONTHS[d.month - 1]} {d.year}",
        "long_us": f"{MONTHS[d.month - 1]} {d.day}, {d.year}",
        "short": f"{d.day:02d} {MONTHS[d.month - 1][:3]} {d.year}",
    }[style]


# ---------------------------------------------------------------- random doc

def random_doc(rng: random.Random, template: str) -> Doc:
    currency = {"modern_eu": "EUR", "us_invoice": "USD"}.get(template) or rng.choice(["GBP", "GBP", "USD", "EUR"])
    if template == "receipt":
        sector = "cafe"
    else:
        sector = rng.choice(["software", "trade", "office", "consulting"])
    suffix = rng.choice(SUFFIX[currency])
    vendor = f"{rng.choice(ADJ)} {rng.choice(NOUN[sector])}{(' ' + suffix) if suffix else ''}"
    city, post = rng.choice(CITIES[currency])
    addr = [f"{rng.randint(1, 240)} {rng.choice(STREETS)}", f"{city} {post}"]
    issue = date(2026, 1, 1) + timedelta(days=rng.randint(0, 330))
    kind = "receipt" if template == "receipt" else "invoice"
    due = None if kind == "receipt" or rng.random() < 0.1 else issue + timedelta(days=rng.choice([7, 14, 30, 30, 60]))

    if kind == "receipt":
        number = rng.choice([f"TXN-{rng.randint(100000, 999999)}", f"{rng.randint(1000, 9999)}-{rng.randint(10, 99)}",
                             None if rng.random() < 0.15 else f"R{rng.randint(10000, 99999)}"])
    else:
        number = rng.choice([f"INV-{issue.year}-{rng.randint(1, 9999):04d}", f"{rng.randint(10000, 99999)}",
                             f"{vendor[:2].upper()}{rng.randint(100, 999)}/{issue.month:02d}",
                             f"#{rng.randint(1000, 9999)}"])

    n_lines = {"multipage": rng.randint(32, 48), "receipt": rng.randint(1, 6)}.get(template, rng.randint(1, 9))
    catalogue = ITEMS[sector]
    lines = []
    for _ in range(n_lines):
        desc, lo, hi = rng.choice(catalogue)
        if "(hours)" in desc or "(days)" in desc:
            q = rng.choice([0.5, 1, 1.5, 2, 2.5, 3, 4, 6, 7.5, 8])
        elif sector == "cafe":
            q = rng.choice([1, 1, 1, 2, 3])
        else:
            q = rng.choice([1, 1, 1, 2, 3, 4, 5, 10, 12, 20])
        unit = round(rng.uniform(lo, hi), 2)
        if template == "multipage":
            desc = f"{desc} [{rng.choice(['SKU', 'Ref', 'Job'])} {rng.randint(1000, 9999)}]"
        lines.append(Line(desc, q, unit))
    if kind == "invoice" and rng.random() < 0.25:
        lines.append(Line("Delivery", 1, round(rng.uniform(4.95, 45), 2)))
    if kind == "invoice" and rng.random() < 0.2:
        gross = sum(l.amount for l in lines)
        lines.append(Line(f"Discount ({rng.choice([5, 10, 15])}%)", 1, -round(gross * 0.1, 2)))

    tax_rate = rng.choice(TAX_RATES[currency])
    date_style = {"GBP": rng.choice(["uk", "long_uk", "short", "iso"]),
                  "USD": rng.choice(["us", "long_us", "iso"]),
                  "EUR": rng.choice(["eu_dot", "iso", "long_uk"])}[currency]
    number_style = "eu" if currency == "EUR" and rng.random() < 0.7 else "uk"
    return Doc(kind=kind, template=template, vendor_name=vendor, vendor_address=addr,
               customer=rng.choice(CUSTOMERS), document_number=number, issue_date=issue, due_date=due,
               currency=currency, tax_rate=tax_rate, tax_inclusive=(kind == "receipt"), lines=lines,
               number_style=number_style, date_style=date_style)


# ---------------------------------------------------------------- templates

def _tax_label(doc: Doc) -> str:
    pct = f"{doc.tax_rate * 100:g}%"
    return {"GBP": f"VAT @ {pct}", "USD": f"Sales tax ({pct})", "EUR": f"MwSt./VAT {pct}"}[doc.currency]


def render_classic(doc: Doc, path: Path, pagesize=A4):
    c = canvas.Canvas(str(path), pagesize=pagesize)
    w, h = pagesize
    c.setFont("Helvetica-Bold", 18)
    c.drawString(20 * mm, h - 25 * mm, doc.vendor_name)
    c.setFont("Helvetica", 9)
    for i, a in enumerate(doc.vendor_address):
        c.drawString(20 * mm, h - 32 * mm - i * 11, a)
    c.setFont("Helvetica-Bold", 22)
    c.drawRightString(w - 20 * mm, h - 25 * mm, "INVOICE")
    c.setFont("Helvetica", 10)
    y = h - 34 * mm
    rows = [("Invoice No:", doc.document_number or "-"), ("Date:", fmt_date(doc.issue_date, doc.date_style))]
    if doc.due_date:
        rows.append(("Due date:", fmt_date(doc.due_date, doc.date_style)))
    for k, v in rows:
        c.drawRightString(w - 55 * mm, y, k)
        c.drawRightString(w - 20 * mm, y, v)
        y -= 13
    c.setFont("Helvetica-Bold", 10)
    c.drawString(20 * mm, h - 60 * mm, "Bill to:")
    c.setFont("Helvetica", 10)
    c.drawString(20 * mm, h - 65 * mm, doc.customer)
    y = h - 82 * mm
    cols = [20 * mm, 120 * mm, 145 * mm, w - 20 * mm]
    c.setFont("Helvetica-Bold", 10)
    c.drawString(cols[0], y, "Description")
    c.drawRightString(cols[1] + 10 * mm, y, "Qty")
    c.drawRightString(cols[2] + 15 * mm, y, "Unit price")
    c.drawRightString(cols[3], y, f"Amount ({doc.currency})")
    c.line(20 * mm, y - 3, w - 20 * mm, y - 3)
    c.setFont("Helvetica", 10)
    y -= 16
    for l in doc.lines:
        c.drawString(cols[0], y, l.description)
        c.drawRightString(cols[1] + 10 * mm, y, qty(l.quantity))
        c.drawRightString(cols[2] + 15 * mm, y, money(l.unit_price, doc))
        c.drawRightString(cols[3], y, money(l.amount, doc))
        y -= 14
    c.line(110 * mm, y + 4, w - 20 * mm, y + 4)
    y -= 8
    for k, v, bold in [("Subtotal", doc.subtotal, False), (_tax_label(doc), doc.tax, False),
                       ("Total due", doc.total, True)]:
        c.setFont("Helvetica-Bold" if bold else "Helvetica", 11 if bold else 10)
        c.drawRightString(cols[2] + 15 * mm, y, k)
        c.drawRightString(cols[3], y, money(v, doc, symbol=True))
        y -= 15
    c.setFont("Helvetica", 8)
    c.drawString(20 * mm, 20 * mm, f"Payment terms: please pay within the stated terms. Thank you for your business.")
    c.save()


def render_modern(doc: Doc, path: Path, pagesize=A4):
    c = canvas.Canvas(str(path), pagesize=pagesize)
    w, h = pagesize
    c.setFillColorRGB(0.12, 0.16, 0.28)
    c.rect(0, h - 40 * mm, w, 40 * mm, fill=1, stroke=0)
    c.setFillColorRGB(1, 1, 1)
    c.setFont("Helvetica-Bold", 16)
    c.drawRightString(w - 18 * mm, h - 18 * mm, doc.vendor_name)
    c.setFont("Helvetica", 9)
    c.drawRightString(w - 18 * mm, h - 25 * mm, ", ".join(doc.vendor_address))
    c.setFont("Helvetica", 28)
    c.drawString(18 * mm, h - 25 * mm, "Invoice")
    c.setFillColorRGB(0.1, 0.1, 0.1)
    c.setFont("Helvetica", 9)
    info = [("Invoice #", doc.document_number or "-"), ("Issued", fmt_date(doc.issue_date, doc.date_style))]
    if doc.due_date:
        info.append(("Payment due", fmt_date(doc.due_date, doc.date_style)))
    info.append(("Billed to", doc.customer))
    x = 18 * mm
    for k, v in info:
        c.setFillColorRGB(0.45, 0.45, 0.5)
        c.drawString(x, h - 52 * mm, k.upper())
        c.setFillColorRGB(0.1, 0.1, 0.1)
        c.setFont("Helvetica-Bold", 10)
        c.drawString(x, h - 58 * mm, v)
        c.setFont("Helvetica", 9)
        x += 45 * mm
    y = h - 78 * mm
    c.setFillColorRGB(0.45, 0.45, 0.5)
    c.drawString(18 * mm, y, "ITEM")
    c.drawRightString(125 * mm, y, "QTY")
    c.drawRightString(155 * mm, y, "RATE")
    c.drawRightString(w - 18 * mm, y, "LINE TOTAL")
    c.setFillColorRGB(0.1, 0.1, 0.1)
    y -= 15
    for l in doc.lines:
        c.setFont("Helvetica", 10)
        c.drawString(18 * mm, y, l.description)
        c.drawRightString(125 * mm, y, qty(l.quantity))
        c.drawRightString(155 * mm, y, money(l.unit_price, doc))
        c.drawRightString(w - 18 * mm, y, money(l.amount, doc))
        c.setStrokeColorRGB(0.88, 0.88, 0.9)
        c.line(18 * mm, y - 5, w - 18 * mm, y - 5)
        y -= 17
    y -= 6
    for k, v in [("Net amount", doc.subtotal), (_tax_label(doc), doc.tax)]:
        c.setFont("Helvetica", 10)
        c.drawRightString(155 * mm, y, k)
        c.drawRightString(w - 18 * mm, y, money(v, doc, symbol=True))
        y -= 15
    c.setFont("Helvetica-Bold", 13)
    c.drawRightString(155 * mm, y - 4, "Amount due")
    c.drawRightString(w - 18 * mm, y - 4, f"{money(doc.total, doc)} {doc.currency}")
    c.save()


def render_us(doc: Doc, path: Path):
    doc.date_style = doc.date_style if doc.date_style in ("us", "long_us", "iso") else "us"
    render_classic(doc, path, pagesize=LETTER)


def render_receipt(doc: Doc, path: Path):
    width = 80 * mm
    height = (110 + 9 * len(doc.lines)) * mm / 2.2 + 60 * mm
    c = canvas.Canvas(str(path), pagesize=(width, height))
    y = height - 12 * mm
    c.setFont("Courier-Bold", 11)
    c.drawCentredString(width / 2, y, doc.vendor_name.upper())
    c.setFont("Courier", 8)
    for a in doc.vendor_address:
        y -= 10
        c.drawCentredString(width / 2, y, a)
    y -= 16
    t = f"{doc.issue_date.strftime('%d/%m/%Y' if doc.currency != 'USD' else '%m/%d/%Y')}  {random.Random(doc.vendor_name).randint(7, 18):02d}:{random.Random(doc.customer).randint(0, 59):02d}"
    c.drawString(5 * mm, y, t)
    if doc.document_number:
        c.drawRightString(width - 5 * mm, y, f"No. {doc.document_number}")
    y -= 8
    c.drawString(5 * mm, y, "-" * 40)
    for l in doc.lines:
        y -= 11
        c.drawString(5 * mm, y, f"{qty(l.quantity)} x {l.description}"[:30])
        c.drawRightString(width - 5 * mm, y, money(l.amount, doc))
        if l.quantity != 1:
            y -= 9
            c.drawString(9 * mm, y, f"@ {money(l.unit_price, doc)}")
    y -= 8
    c.drawString(5 * mm, y, "-" * 40)
    c.setFont("Courier-Bold", 10)
    y -= 13
    c.drawString(5 * mm, y, "TOTAL")
    c.drawRightString(width - 5 * mm, y, money(doc.total, doc, symbol=True))
    c.setFont("Courier", 8)
    y -= 12
    c.drawString(5 * mm, y, f"Net")
    c.drawRightString(width - 5 * mm, y, money(doc.subtotal, doc))
    y -= 10
    c.drawString(5 * mm, y, f"{_tax_label(doc)} incl.")
    c.drawRightString(width - 5 * mm, y, money(doc.tax, doc))
    y -= 14
    c.drawString(5 * mm, y, f"CARD {doc.currency}")
    c.drawRightString(width - 5 * mm, y, money(doc.total, doc))
    y -= 16
    c.drawCentredString(width / 2, y, "Thank you - please come again")
    c.save()


def render_multipage(doc: Doc, path: Path):
    pagesize = A4
    c = canvas.Canvas(str(path), pagesize=pagesize)
    w, h = pagesize
    per_page = 22
    pages = [doc.lines[i:i + per_page] for i in range(0, len(doc.lines), per_page)]
    for p, chunk in enumerate(pages, 1):
        c.setFont("Helvetica-Bold", 14)
        c.drawString(20 * mm, h - 20 * mm, doc.vendor_name)
        c.setFont("Helvetica", 9)
        c.drawString(20 * mm, h - 26 * mm, " | ".join(doc.vendor_address))
        c.drawRightString(w - 20 * mm, h - 20 * mm, f"Tax invoice {doc.document_number or ''}")
        c.drawRightString(w - 20 * mm, h - 26 * mm, f"Page {p} of {len(pages)}")
        if p == 1:
            c.drawString(20 * mm, h - 36 * mm, f"Invoice date: {fmt_date(doc.issue_date, doc.date_style)}")
            if doc.due_date:
                c.drawString(20 * mm, h - 41 * mm, f"Due: {fmt_date(doc.due_date, doc.date_style)}")
            c.drawString(110 * mm, h - 36 * mm, f"Customer: {doc.customer}")
        y = h - 52 * mm
        c.setFont("Helvetica-Bold", 9)
        c.drawString(20 * mm, y, "Description")
        c.drawRightString(135 * mm, y, "Qty")
        c.drawRightString(160 * mm, y, "Unit")
        c.drawRightString(w - 20 * mm, y, "Total")
        c.setFont("Helvetica", 9)
        y -= 13
        for l in chunk:
            c.drawString(20 * mm, y, l.description)
            c.drawRightString(135 * mm, y, qty(l.quantity))
            c.drawRightString(160 * mm, y, money(l.unit_price, doc))
            c.drawRightString(w - 20 * mm, y, money(l.amount, doc))
            y -= 12
        if p < len(pages):
            c.setFont("Helvetica-Oblique", 8)
            c.drawRightString(w - 20 * mm, y - 6, "Continued on next page")
        else:
            y -= 10
            c.setFont("Helvetica", 10)
            for k, v in [("Subtotal", doc.subtotal), (_tax_label(doc), doc.tax), ("TOTAL", doc.total)]:
                c.drawRightString(160 * mm, y, k)
                c.drawRightString(w - 20 * mm, y, money(v, doc, symbol=True))
                y -= 14
        c.showPage()
    c.save()


RENDERERS = {"classic": render_classic, "modern_eu": render_modern, "modern": render_modern,
             "us_invoice": render_us, "receipt": render_receipt, "multipage": render_multipage}


# ---------------------------------------------------------------- degradation

def scan_pages(pdf: Path, rng: random.Random, dpi: int = 130) -> list[Image.Image]:
    import numpy as np
    out = []
    for page in convert_from_path(str(pdf), dpi=dpi):
        img = page.convert("L")
        img = img.rotate(rng.uniform(-1.8, 1.8), expand=True, fillcolor=245, resample=Image.BICUBIC)
        arr = np.asarray(img).astype("float32")
        arr = arr * rng.uniform(0.85, 0.95) + rng.uniform(8, 25)
        arr += np.random.default_rng(rng.randint(0, 2**31)).normal(0, rng.uniform(4, 10), arr.shape)
        img = Image.fromarray(arr.clip(0, 255).astype("uint8"))
        img = img.filter(ImageFilter.GaussianBlur(rng.uniform(0.3, 0.8)))
        out.append(img)
    return out


# ---------------------------------------------------------------- suite

PLAN = [  # (template, variant, difficulty)
    ("classic", "pdf", "easy"), ("modern", "pdf", "easy"), ("us_invoice", "pdf", "easy"),
    ("modern_eu", "pdf", "medium"), ("receipt", "pdf", "easy"), ("classic", "scan_pdf", "medium"),
    ("receipt", "image", "medium"), ("modern_eu", "scan_pdf", "hard"), ("multipage", "pdf", "hard"),
    ("us_invoice", "image", "medium"), ("multipage", "scan_pdf", "hard"), ("modern", "image", "medium"),
]


def make_task(task_dir: Path, rng: random.Random, template: str, variant: str, difficulty: str, task_id: str):
    doc = random_doc(rng, template)
    (task_dir / "input").mkdir(parents=True, exist_ok=True)
    tmp_pdf = task_dir / "_render.pdf"
    RENDERERS[template](doc, tmp_pdf)
    if variant == "pdf":
        name = "document.pdf"
        shutil.move(tmp_pdf, task_dir / "input" / name)
    else:
        pages = scan_pages(tmp_pdf, rng)
        tmp_pdf.unlink()
        if variant == "image" and len(pages) == 1:
            name = "photo.jpg"
            pages[0].convert("RGB").save(task_dir / "input" / name, quality=rng.randint(60, 80))
        else:
            name = "scan.pdf"
            pages[0].convert("RGB").save(task_dir / "input" / name, save_all=True,
                                         append_images=[p.convert("RGB") for p in pages[1:]], resolution=130)
    (task_dir / "expected.json").write_text(json.dumps(doc.truth(), indent=2, ensure_ascii=False))
    meta = {"id": task_id, "template": template, "variant": variant, "difficulty": difficulty,
            "input": f"input/{name}", "kind": doc.kind, "n_lines": len(doc.lines),
            "number_style": doc.number_style, "date_style": doc.date_style}
    (task_dir / "meta.json").write_text(json.dumps(meta, indent=2))
    return meta


def build_suite(out: Path, count: int, seed: int, prefix: str):
    rng = random.Random(seed)
    out.mkdir(parents=True, exist_ok=True)
    metas = []
    for i in range(count):
        template, variant, difficulty = PLAN[i % len(PLAN)]
        tid = f"{prefix}-{i + 1:03d}"
        metas.append(make_task(out / tid, rng, template, variant, difficulty, tid))
    (out / "index.json").write_text(json.dumps({"seed_hint": "private" if prefix == "h" else seed,
                                                "count": count, "tasks": metas}, indent=2))
    return metas


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--count", type=int, default=10)
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--prefix", default="p")
    a = ap.parse_args()
    metas = build_suite(Path(a.out), a.count, a.seed, a.prefix)
    print(f"wrote {len(metas)} tasks to {a.out}")


if __name__ == "__main__":
    main()
