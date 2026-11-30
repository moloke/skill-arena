"""Hard tier: documents built around the things that actually break extraction.

Each document mixes several of these traps (all with exact ground truth):
  - several dates (order, delivery, invoice, due) and reference numbers (PO, order, account, invoice)
  - deposit already paid, so "balance due" differs from the invoice total
  - mixed tax rates per line, with a per-rate breakdown
  - per-line discounts (amount = qty x unit x (1 - discount))
  - long descriptions that wrap onto a second line
  - quantities and unit prices with 3 decimals
  - multi-page tables with "carried forward" / "brought forward" rows (not line items)
  - Swiss (1'234.50) and German (1.234,50) number formats
  - bad phone photos: perspective skew, shadow, low resolution, heavy JPEG, sometimes sideways

Usage:  python -m arena.generate_hard --out DIR --count N --seed S --prefix x
"""
from __future__ import annotations

import argparse
import json
import random
import shutil
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter
from pdf2image import convert_from_path
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from arena.generate_invoices import ADJ, CUSTOMERS, MONTHS, STREETS

NOUNS = ["Engineering Supplies", "Facilities Services", "Lab Consumables", "Print & Signage", "IT Hardware",
         "Catering Wholesale", "Fleet Services", "Building Materials"]
SUFFIX = {"GBP": ["Ltd", "Limited"], "EUR": ["GmbH", "B.V.", "SARL"], "CHF": ["AG", "GmbH"], "USD": ["Inc.", "LLC"]}
RATES = {"GBP": (0.20, 0.0, "VAT"), "EUR": (0.19, 0.07, "MwSt."), "CHF": (0.081, 0.026, "MWST"), "USD": (0.0825, 0.0, "Sales tax")}
SYMBOL = {"GBP": "£", "EUR": "€", "CHF": "CHF ", "USD": "$"}
ITEMS = [
    ("Stainless steel hex bolts M8 x 40mm, A2 grade, box of 200", 18, 45),
    ("Nitrile examination gloves, powder free, size L (carton of 10 boxes)", 30, 75),
    ("Preventive maintenance visit - HVAC units 1-4, including filter replacement", 180, 620),
    ("Diesel fuel (litres)", 1.2, 1.9),
    ("Labour - qualified electrician (hours)", 38, 72),
    ("Recycled A4 copier paper 80gsm, pallet of 200 reams", 380, 640),
    ("27-inch IPS monitor with height-adjustable stand and USB-C hub", 210, 390),
    ("Deep clean of kitchen extraction ducting, per linear metre", 22, 48),
    ("Vinyl banner 3m x 1m, full colour, eyelets every 50cm", 45, 120),
    ("Bottled water 500ml (case of 24)", 4.5, 9.5),
    ("Annual licence - asset tracking module (per site)", 450, 1400),
    ("Delivery and installation", 35, 150),
    ("Disposal of hazardous waste - WEEE category 3 (kg)", 0.85, 2.4),
    ("Ready-mix concrete C30 (cubic metres)", 95, 140),
]


@dataclass
class Line:
    description: str
    quantity: float
    unit_price: float
    discount: float
    rate: float

    @property
    def amount(self) -> float:
        return round(self.quantity * self.unit_price * (1 - self.discount), 2)


@dataclass
class Doc:
    vendor: str
    address: list[str]
    customer: str
    currency: str
    invoice_no: str
    po_no: str
    order_no: str
    account_no: str
    order_date: date
    delivery_date: date
    issue_date: date
    due_date: date
    lines: list[Line] = field(default_factory=list)
    deposit: float = 0.0
    style: str = "uk"

    @property
    def subtotal(self):
        return round(sum(l.amount for l in self.lines), 2)

    def tax_by_rate(self):
        out = {}
        for l in self.lines:
            out[l.rate] = out.get(l.rate, 0.0) + l.amount
        return {r: (round(base, 2), round(base * r, 2)) for r, base in sorted(out.items(), reverse=True)}

    @property
    def tax(self):
        return round(sum(t for _, t in self.tax_by_rate().values()), 2)

    @property
    def total(self):
        return round(self.subtotal + self.tax, 2)

    def truth(self):
        return {
            "vendor_name": self.vendor, "document_number": self.invoice_no,
            "issue_date": self.issue_date.isoformat(), "due_date": self.due_date.isoformat(),
            "currency": self.currency, "subtotal": self.subtotal, "tax": self.tax, "total": self.total,
            "line_items": [{"description": l.description, "quantity": l.quantity, "unit_price": l.unit_price,
                            "amount": l.amount} for l in self.lines],
        }


def num(x: float, doc: Doc, dp: int = 2) -> str:
    s = f"{abs(x):,.{dp}f}"
    if doc.style == "de":
        s = s.replace(",", "X").replace(".", ",").replace("X", ".")
    elif doc.style == "ch":
        s = s.replace(",", "'")
    return ("-" if x < 0 else "") + s


def money(x: float, doc: Doc) -> str:
    return f"{SYMBOL[doc.currency]}{num(x, doc)}" if doc.style != "de" else f"{num(x, doc)} {SYMBOL[doc.currency].strip()}"


def d(dt: date, doc: Doc) -> str:
    return {"uk": dt.strftime("%d/%m/%Y"), "de": dt.strftime("%d.%m.%Y"), "ch": dt.strftime("%d.%m.%Y"),
            "us": dt.strftime("%m/%d/%Y")}[doc.style]


def random_doc(rng: random.Random, n_lines: int) -> Doc:
    currency = rng.choice(["GBP", "GBP", "EUR", "CHF", "USD"])
    style = {"GBP": "uk", "EUR": "de", "CHF": "ch", "USD": "us"}[currency]
    vendor = f"{rng.choice(ADJ)} {rng.choice(NOUNS)} {rng.choice(SUFFIX[currency])}"
    issue = date(2026, 1, 5) + timedelta(days=rng.randint(0, 320))
    hi, lo, _ = RATES[currency]
    lines = []
    for _ in range(n_lines):
        desc, a, b = rng.choice(ITEMS)
        if "(litres)" in desc or "(kg)" in desc or "cubic" in desc:
            q = round(rng.uniform(5, 400), 3)
            u = round(rng.uniform(a, b), 3)
        elif "(hours)" in desc:
            q = rng.choice([1.5, 2.25, 3.75, 6, 7.5])
            u = round(rng.uniform(a, b), 2)
        else:
            q = rng.choice([1, 2, 3, 4, 6, 10, 12, 25])
            u = round(rng.uniform(a, b), 2)
        disc = rng.choice([0, 0, 0, 0.05, 0.1, 0.125])
        rate = lo if (lo != hi and rng.random() < 0.3) else hi
        lines.append(Line(desc, q, u, disc, rate))
    total_guess = sum(l.amount for l in lines) * (1 + hi)
    deposit = round(total_guess * rng.choice([0.2, 0.25, 0.3, 0.5]), 2) if rng.random() < 0.5 else 0.0
    city = {"GBP": ["Peterborough PE2 6FL", "Leeds LS11 5DQ"], "EUR": ["Hamburg 20095", "Köln 50667"],
            "CHF": ["Zürich 8005", "Basel 4051"], "USD": ["Austin TX 78701", "Denver CO 80202"]}[currency]
    return Doc(vendor=vendor, address=[f"Unit {rng.randint(1, 40)}, {rng.choice(STREETS)}", rng.choice(city)],
               customer=rng.choice(CUSTOMERS), currency=currency,
               invoice_no=rng.choice([f"INV{rng.randint(100000, 999999)}", f"{issue.year}-{rng.randint(1000, 9999)}",
                                      f"RE-{rng.randint(10000, 99999)}"]),
               po_no=f"PO-{rng.randint(40000, 49999)}", order_no=f"SO{rng.randint(700000, 799999)}",
               account_no=f"{rng.randint(10, 99)}-{rng.randint(1000, 9999)}",
               order_date=issue - timedelta(days=rng.randint(10, 40)),
               delivery_date=issue - timedelta(days=rng.randint(1, 9)), issue_date=issue,
               due_date=issue + timedelta(days=rng.choice([14, 30, 45, 60])), lines=lines, deposit=deposit, style=style)


LABELS = {
    "uk": dict(inv="Invoice no.", date="Invoice date / tax point", due="Payment due", po="Your PO", order="Our order ref",
               acct="Account no.", od="Order date", dd="Delivery date", net="Net total", total="Invoice total",
               dep="Less: deposit received", bal="BALANCE DUE", disc="Disc.", cf="Carried forward", bf="Brought forward"),
    "de": dict(inv="Rechnung Nr.", date="Rechnungsdatum", due="Zahlbar bis", po="Ihre Bestellung", order="Auftrag",
               acct="Kunden-Nr.", od="Bestelldatum", dd="Lieferdatum", net="Nettobetrag", total="Rechnungsbetrag",
               dep="Abzgl. Anzahlung", bal="ZAHLBETRAG", disc="Rabatt", cf="Übertrag", bf="Übertrag"),
    "ch": dict(inv="Rechnung Nr.", date="Rechnungsdatum", due="Zahlbar bis", po="Ihre Bestellung", order="Auftrag",
               acct="Kunden-Nr.", od="Bestelldatum", dd="Lieferdatum", net="Total exkl. MWST", total="Total inkl. MWST",
               dep="Abzgl. Anzahlung", bal="OFFENER BETRAG", disc="Rabatt", cf="Übertrag", bf="Übertrag"),
    "us": dict(inv="Invoice #", date="Invoice date", due="Due date", po="Customer PO", order="Sales order",
               acct="Account", od="Order date", dd="Ship date", net="Subtotal", total="Invoice total",
               dep="Less: payment received", bal="AMOUNT DUE", disc="Disc", cf="Continued", bf="Continued from previous page"),
}


def wrap(text: str, width: int) -> list[str]:
    out, cur = [], ""
    for w in text.split():
        if len(cur) + len(w) + 1 > width and cur:
            out.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    return out + [cur]


def render(doc: Doc, path: Path, rng: random.Random):
    L = LABELS[doc.style]
    c = canvas.Canvas(str(path), pagesize=A4)
    w, h = A4
    per_page = rng.choice([9, 11, 13])
    pages = [doc.lines[i:i + per_page] for i in range(0, len(doc.lines), per_page)]
    running = 0.0
    tax_label = RATES[doc.currency][2]
    for p, chunk in enumerate(pages, 1):
        y = h - 18 * mm
        if p == 1:
            # balance-due box at the top competes with the real total
            due_amt = doc.total - doc.deposit
            c.setFont("Helvetica-Bold", 15)
            c.drawString(18 * mm, y, doc.vendor)
            c.setFont("Helvetica", 8)
            c.drawString(18 * mm, y - 11, " · ".join(doc.address))
            c.rect(w - 78 * mm, y - 16, 60 * mm, 22, stroke=1, fill=0)
            c.setFont("Helvetica-Bold", 10)
            c.drawString(w - 76 * mm, y - 9, f"{L['bal']}: {money(due_amt, doc)}")
            y -= 34
            c.setFont("Helvetica", 8.5)
            meta = [(L["acct"], doc.account_no), (L["po"], doc.po_no), (L["order"], doc.order_no),
                    (L["od"], d(doc.order_date, doc)), (L["dd"], d(doc.delivery_date, doc)),
                    (L["inv"], doc.invoice_no), (L["date"], d(doc.issue_date, doc)), (L["due"], d(doc.due_date, doc))]
            rng.shuffle(meta)
            for i, (k, v) in enumerate(meta):
                col, row = i % 2, i // 2
                c.drawString(18 * mm + col * 85 * mm, y - row * 11, f"{k}:")
                c.drawString(58 * mm + col * 85 * mm, y - row * 11, v)
            y -= 4 * 11 + 8
            c.drawString(18 * mm, y, f"{'Bill to' if doc.style in ('uk', 'us') else 'Rechnungsempfänger'}: {doc.customer}")
            y -= 16
        else:
            c.setFont("Helvetica", 8)
            c.drawString(18 * mm, y, f"{doc.vendor} · {L['inv']} {doc.invoice_no} · page {p}/{len(pages)}")
            y -= 18
        c.setFont("Helvetica-Bold", 8)
        cols = [18 * mm, 112 * mm, 132 * mm, 152 * mm, 166 * mm, w - 16 * mm]
        for x, t, right in [(cols[0], "Description", False), (cols[1], "Qty", True), (cols[2], "Unit", True),
                            (cols[3], L["disc"], True), (cols[4], tax_label, True), (cols[5], "Amount", True)]:
            (c.drawRightString if right else c.drawString)(x + (8 * mm if right and x != cols[5] else 0), y, t)
        c.line(18 * mm, y - 3, w - 16 * mm, y - 3)
        y -= 13
        c.setFont("Helvetica", 8)
        if p > 1:
            c.setFont("Helvetica-Oblique", 8)
            c.drawString(cols[0], y, L["bf"])
            c.drawRightString(cols[5], y, num(running, doc))
            c.setFont("Helvetica", 8)
            y -= 12
        for l in chunk:
            parts = wrap(l.description, rng.choice([38, 44]))
            c.drawString(cols[0], y, parts[0])
            dp = 3 if l.quantity != round(l.quantity, 2) else (2 if l.quantity != int(l.quantity) else 0)
            c.drawRightString(cols[1] + 8 * mm, y, num(l.quantity, doc, dp))
            udp = 3 if l.unit_price != round(l.unit_price, 2) else 2
            c.drawRightString(cols[2] + 8 * mm, y, num(l.unit_price, doc, udp))
            c.drawRightString(cols[3] + 8 * mm, y, f"{l.discount * 100:g}%" if l.discount else "")
            c.drawRightString(cols[4] + 8 * mm, y, f"{l.rate * 100:g}%")
            c.drawRightString(cols[5], y, num(l.amount, doc))
            for extra in parts[1:]:
                y -= 10
                c.drawString(cols[0] + 3 * mm, y, extra)
            y -= 13
            running += l.amount
        if p < len(pages):
            c.setFont("Helvetica-Oblique", 8)
            c.drawString(cols[0], y, L["cf"])
            c.drawRightString(cols[5], y, num(round(running, 2), doc))
            c.showPage()
            continue
        y -= 6
        c.line(110 * mm, y + 4, w - 16 * mm, y + 4)
        rows = [(L["net"], doc.subtotal)]
        for r, (base, tax) in doc.tax_by_rate().items():
            rows.append((f"{tax_label} {r * 100:g}% on {num(base, doc)}", tax))
        rows.append((L["total"], doc.total))
        if doc.deposit:
            rows += [(L["dep"], -doc.deposit), (L["bal"], round(doc.total - doc.deposit, 2))]
        for k, v in rows:
            c.setFont("Helvetica-Bold" if k in (L["total"], L["bal"]) else "Helvetica", 8.5)
            c.drawRightString(165 * mm, y - 4, k)
            c.drawRightString(cols[5], y - 4, money(v, doc))
            y -= 12
        c.showPage()
    c.save()


def bad_photo(pdf: Path, rng: random.Random) -> list[Image.Image]:
    out = []
    for page in convert_from_path(str(pdf), dpi=rng.choice([96, 105, 115])):
        img = page.convert("RGB")
        W, H = img.size
        m = 0.06
        quad = [rng.uniform(0, m) * W, rng.uniform(0, m) * H, rng.uniform(0, m) * W, H - rng.uniform(0, m) * H,
                W - rng.uniform(0, m) * W, H - rng.uniform(0, m) * H, W - rng.uniform(0, m) * W, rng.uniform(0, m) * H]
        img = img.transform((W, H), Image.QUAD, quad, resample=Image.BICUBIC, fillcolor=(120, 110, 100))
        arr = np.asarray(img).astype("float32")
        gx = np.linspace(rng.uniform(0.55, 0.8), 1.0, W)[None, :, None]
        gy = np.linspace(1.0, rng.uniform(0.7, 0.95), H)[:, None, None]
        arr = arr * gx * gy * np.array([1.0, 0.97, 0.9])  # warm indoor light + shadow
        arr += np.random.default_rng(rng.randint(0, 2**31)).normal(0, 7, arr.shape)
        img = Image.fromarray(arr.clip(0, 255).astype("uint8")).filter(ImageFilter.GaussianBlur(rng.uniform(0.5, 0.9)))
        if rng.random() < 0.35:
            img = img.rotate(rng.choice([90, 270]), expand=True)
        out.append(img)
    return out


VARIANTS = [("pdf", 0), ("photo", 0), ("pdf", 1), ("photo", 1), ("scan_pdf", 1), ("photo", 0)]


def build(out: Path, count: int, seed: int, prefix: str):
    rng = random.Random(seed)
    out.mkdir(parents=True, exist_ok=True)
    metas = []
    for i in range(count):
        variant, multipage = VARIANTS[i % len(VARIANTS)]
        doc = random_doc(rng, rng.randint(16, 26) if multipage else rng.randint(4, 9))
        tid = f"{prefix}-{i + 1:03d}"
        td = out / tid
        (td / "input").mkdir(parents=True, exist_ok=True)
        tmp = td / "_r.pdf"
        render(doc, tmp, rng)
        if variant == "pdf":
            name = "document.pdf"
            shutil.move(tmp, td / "input" / name)
        else:
            pages = bad_photo(tmp, rng)
            tmp.unlink()
            if variant == "photo" and len(pages) == 1:
                name = "photo.jpg"
                pages[0].save(td / "input" / name, quality=rng.randint(32, 48))
            else:
                name = "photos.pdf" if variant == "photo" else "scan.pdf"
                pages[0].save(td / "input" / name, save_all=True, append_images=pages[1:], resolution=100)
        (td / "expected.json").write_text(json.dumps(doc.truth(), indent=2, ensure_ascii=False))
        meta = {"id": tid, "template": "hard_multipage" if multipage else "hard", "variant": variant,
                "difficulty": "hard", "input": f"input/{name}", "kind": "invoice", "n_lines": len(doc.lines),
                "number_style": doc.style, "deposit": bool(doc.deposit)}
        (td / "meta.json").write_text(json.dumps(meta, indent=2))
        metas.append(meta)
    (out / "index.json").write_text(json.dumps({"count": count, "tasks": metas}, indent=2))
    return metas


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--count", type=int, default=6)
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--prefix", default="x")
    a = ap.parse_args()
    print(f"wrote {len(build(Path(a.out), a.count, a.seed, a.prefix))} tasks")
