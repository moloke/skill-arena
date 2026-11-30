"""Bank statement suite: long, multi-page statements built around what breaks extraction.

Four layouts, each with exact ground truth:
  uk_daily     Paid out / Paid in columns; date only on the first row of each day and the
               running balance only on the last row of each day; carried/brought-forward rows
  uk_signed    one signed Amount column; balances with CR/DR suffixes (overdrafts happen)
  de_konto     German Kontoauszug: dd.mm. dates without a year, 1.234,56 numbers,
               Soll/Haben columns, "Übertrag" rows at page breaks, no running balance
  us_checking  transactions grouped by type (deposits, checks, electronic, card), not by date;
               MM/DD dates without a year, withdrawals printed as positive numbers, section totals
Shared traps: statement periods that cross New Year (no year printed on rows), descriptions that
wrap onto a second line, foreign-currency card payments followed by a separate fee row,
identical transactions on the same day.

Inputs come as digital PDFs, scanned PDFs or phone photos of every page.

Usage:  python -m arena.generate_statements --out DIR --count N --seed S --prefix x
"""
from __future__ import annotations

import argparse
import json
import random
import shutil
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from reportlab.lib.pagesizes import A4, letter
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

TEMPLATES = ["uk_daily", "uk_signed", "de_konto", "us_checking"]
VARIANTS = ["pdf", "scan_pdf", "photo"]
DIFFICULTY = {"pdf": "digital", "scan_pdf": "scan", "photo": "photo"}

BANKS = {
    "uk_daily": ["Fenland Building Society", "Northgate Bank plc", "Harbour & Lane Bank"],
    "uk_signed": ["Calder Valley Bank", "Moorside Savings Bank plc", "Tamar Mutual"],
    "de_konto": ["Rheintal Sparkasse", "Volksbank Mittelland eG", "Hanse Privatbank AG"],
    "us_checking": ["First Prairie Bank, N.A.", "Cascade Federal Credit Union", "Lakeshore Trust Bank"],
}
HOLDERS = ["MR J A OKAFOR", "MS R PATEL", "DR S MCALLISTER", "MRS H NOWAK", "MR T ADEYEMI", "MISS C DUBOIS"]

UK_OUT = [("TESCO STORES 3021", 4, 95), ("SAINSBURYS S/MKT", 3, 80), ("COSTA COFFEE 41922", 2.5, 9),
          ("TFL TRAVEL CH", 1.75, 14), ("AMAZON.CO.UK*2K4L1", 6, 120), ("PRET A MANGER", 3, 12),
          ("SHELL WISBECH RD", 25, 85), ("BOOTS 1123", 3, 40), ("DELIVEROO", 12, 45), ("ARGOS LTD", 8, 150),
          ("UBER *TRIP", 6, 35), ("PAYPAL *EBAY", 5, 90), ("GREGGS 0412", 1.5, 8), ("JOHN LEWIS", 15, 220)]
UK_DD = [("BRITISH GAS", 45, 160), ("THAMES WATER", 25, 60), ("PETERBOROUGH CC CTAX", 110, 210),
         ("VODAFONE LTD", 12, 45), ("SPOTIFY", 11.99, 11.99), ("NETFLIX.COM", 10.99, 17.99)]
UK_IN = [("SALARY ACME ENGINEERING LTD", 1800, 3600), ("TRANSFER FROM 20-11-04 31884410", 50, 600),
         ("REFUND AMAZON.CO.UK", 6, 90), ("HMRC TAX REFUND", 40, 400)]
UK_FX = [("AMAZON.DE", "EUR"), ("RYANAIR DAC", "EUR"), ("STEAM GAMES", "USD"), ("BOOKING.COM", "EUR"), ("APPLE.COM/BILL", "USD")]
UK_REFS = ["REF 0042 8812 76", "ON 12 MAR BCC", "VIA MOBILE - PYMT", "FP 14/03/26 1402 5739284", "CARD 4417 CONTACTLESS"]

DE_OUT = [("Kartenzahlung REWE SAGT DANKE 4711", 6, 110), ("Kartenzahlung EDEKA CENTER", 5, 90),
          ("Lastschrift Stadtwerke Mittelland Strom", 60, 140), ("Lastschrift Telekom Deutschland GmbH", 30, 70),
          ("Kartenzahlung DB Vertrieb GmbH", 9, 140), ("Kartenzahlung Rossmann 2231", 3, 35),
          ("Lastschrift PayPal Europe S.a.r.l.", 8, 120), ("Kartenzahlung ARAL Station 0815", 30, 90),
          ("Bargeldauszahlung GA 33002", 50, 300)]
DE_IN = [("Gutschrift Gehalt ACME Maschinenbau GmbH", 2200, 4100), ("Gutschrift Erstattung Krankenkasse", 20, 300),
         ("Gutschrift Kindergeld Familienkasse", 255, 255)]
DE_REFS = ["EREF+ 2026-0311-88213 MREF+ M-44021", "End-to-End-Ref.: NOTPROVIDED", "Kartenzahlung girocard 12:41",
           "SVWZ+ Rechnung 4471-22", "Mandatsref. KDNR 0091882"]

US_DEP = [("Direct Deposit ACME CORP PAYROLL PPD ID: 9111111101", 1400, 3200), ("Zelle Payment From J SMITH", 20, 400),
          ("Mobile Deposit Ref 004418", 50, 900), ("Venmo Cashout PPD ID: 3264681992", 15, 250)]
US_ELEC = [("Comcast Cable 8774 ACH", 60, 140), ("State Farm Insurance PPD", 80, 190), ("Citi Card Online Payment", 100, 900),
           ("Duke Energy Payment", 70, 210)]
US_CARD = [("Card Purchase Whole Foods Mkt", 9, 140), ("Card Purchase Shell Oil 5744", 25, 70), ("Card Purchase Target T-2181", 8, 160),
           ("Card Purchase Starbucks Store 11234", 4, 12), ("Card Purchase Amazon Mktpl*2B7", 6, 120),
           ("ATM Withdrawal 1450 Main St", 40, 200), ("Card Purchase Trader Joe's #552", 15, 120)]
US_REFS = ["Card 4417 Trace 021000021448", "Ref# 0314 A7Z9", "Web ID: 1462141101"]


@dataclass
class Txn:
    date: date
    desc: str
    amount: float
    desc2: str | None = None
    kind: str = "card"     # dep | check | elec | card | fee | dd | in
    balance: float = 0.0

    def full_desc(self) -> str:
        return f"{self.desc} {self.desc2}" if self.desc2 else self.desc


def _amt(rng, lo, hi):
    return round(rng.uniform(lo, hi), 2) if lo != hi else lo


def make_txns(rng: random.Random, template: str, start: date, end: date, n: int, opening: float) -> list[Txn]:
    days = [(start + timedelta(days=i)) for i in range((end - start).days + 1)]
    dates = sorted(rng.choice(days) for _ in range(n))
    out: list[Txn] = []
    check_no = rng.randint(1001, 3400)
    for d in dates:
        r = rng.random()
        if template.startswith("uk"):
            if r < 0.10:
                m, lo, hi = rng.choice(UK_IN)
                t = Txn(d, m, _amt(rng, lo, hi), kind="in")
            elif r < 0.22:
                m, lo, hi = rng.choice(UK_DD)
                t = Txn(d, m, -_amt(rng, lo, hi), kind="dd")
            elif r < 0.28:
                m, cur = rng.choice(UK_FX)
                gbp = round(rng.uniform(8, 260), 2)
                rate = round(rng.uniform(1.12, 1.19) if cur == "EUR" else rng.uniform(1.24, 1.31), 4)
                t = Txn(d, m, -gbp, desc2=f"{cur} {gbp * rate:,.2f} @ {rate}", kind="fx")
                out.append(t)
                t = Txn(d, "NON-STERLING TRANSACTION FEE", -round(gbp * 0.0299, 2), kind="fee")
            else:
                m, lo, hi = rng.choice(UK_OUT)
                t = Txn(d, m, -_amt(rng, lo, hi), kind="card")
            if t.kind != "fee" and rng.random() < 0.18:
                t.desc2 = t.desc2 or rng.choice(UK_REFS)
        elif template == "de_konto":
            if r < 0.12:
                m, lo, hi = rng.choice(DE_IN)
                t = Txn(d, m, _amt(rng, lo, hi), kind="in")
            else:
                m, lo, hi = rng.choice(DE_OUT)
                t = Txn(d, m, -_amt(rng, lo, hi), kind="card")
            if rng.random() < 0.35:
                t.desc2 = rng.choice(DE_REFS)
        else:
            if r < 0.12:
                m, lo, hi = rng.choice(US_DEP)
                t = Txn(d, m, _amt(rng, lo, hi), kind="dep")
            elif r < 0.20:
                t = Txn(d, f"Check {check_no}", -round(rng.uniform(25, 1400), 2), kind="check")
                check_no += rng.choice([1, 1, 2])
            elif r < 0.34:
                m, lo, hi = rng.choice(US_ELEC)
                t = Txn(d, m, -_amt(rng, lo, hi), kind="elec")
            else:
                m, lo, hi = rng.choice(US_CARD)
                t = Txn(d, m, -_amt(rng, lo, hi), kind="card")
            if t.kind in ("card", "elec") and rng.random() < 0.2:
                t.desc2 = rng.choice(US_REFS)
        out.append(t)
        if t.kind == "card" and rng.random() < 0.05:  # identical twin on the same day
            out.append(Txn(d, t.desc, t.amount, t.desc2, t.kind))
    bal = opening
    for t in out:
        bal = round(bal + t.amount, 2)
        t.balance = bal
    return out


# ------------------------------------------------------------------ number/date formats

def f_uk(x: float) -> str:
    return f"{abs(x):,.2f}"


def f_de(x: float) -> str:
    return f"{abs(x):,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def f_crdr(x: float) -> str:
    return f"{abs(x):,.2f} {'DR' if x < 0 else 'CR'}"


# ------------------------------------------------------------------ rendering

class Page:
    def __init__(self, c, size, rng):
        self.c, self.w, self.h, self.rng = c, size[0], size[1], rng

    def text(self, x, y, s, size=8, bold=False, right=False):
        self.c.setFont("Helvetica-Bold" if bold else "Helvetica", size)
        (self.c.drawRightString if right else self.c.drawString)(x * mm, y, s)


def render(st: dict, path: Path, rng: random.Random) -> int:
    tpl = st["template"]
    size = letter if tpl == "us_checking" else A4
    c = canvas.Canvas(str(path), pagesize=size)
    pg = Page(c, size, rng)
    per_page = rng.randint(44, 58)
    rows = layout_rows(st, rng)
    page_no, i, pages = 0, 0, 0
    bal_cols = tpl in ("uk_daily", "uk_signed")
    while i < len(rows) or page_no == 0:
        page_no += 1
        y = header(pg, st, page_no)
        if page_no == 1:
            y = summary_box(pg, st, y)
        y = column_heads(pg, tpl, y)
        if page_no > 1 and (bal_cols or tpl == "de_konto"):
            y = carry_row(pg, st, rows, i, y, brought=True)
        if page_no > 1 and tpl == "us_checking" and "section" not in rows[i]:
            sec = next(r["section"] for r in reversed(rows[:i]) if "section" in r)
            y = draw_row(pg, tpl, {"section": f"{sec} (continued)"}, y)
        taken = 0
        while i < len(rows) and taken < per_page:
            r = rows[i]
            span = 2 if r.get("desc2") else 1
            if taken + span > per_page or y - 11 * span < 32 * mm:
                break
            if r.get("section") and taken > per_page - 4:
                break  # don't strand a section heading at the bottom of a page
            y = draw_row(pg, tpl, r, y)
            taken += span
            i += 1
        if i < len(rows) and (bal_cols or tpl == "de_konto"):
            y = carry_row(pg, st, rows, i, y, brought=False)
        if i >= len(rows):
            y = closing(pg, st, y)
        pg.text(18, 12 * mm, f"Page {page_no}" + ("  -  continued overleaf" if i < len(rows) else ""), 7)
        c.showPage()
        pages += 1
    c.save()
    return pages


def layout_rows(st, rng) -> list[dict]:
    tpl, tx = st["template"], st["txns"]
    rows = []
    if tpl == "us_checking":
        groups = [("DEPOSITS AND ADDITIONS", "dep"), ("CHECKS PAID", "check"),
                  ("ELECTRONIC WITHDRAWALS", "elec"), ("ATM & DEBIT CARD WITHDRAWALS", "card")]
        for title, kind in groups:
            items = [t for t in tx if t.kind == kind]
            rows.append({"section": title})
            for t in items:
                rows.append({"t": t, "desc2": t.desc2})
            rows.append({"total": f"Total {title.title()}", "amount": sum(abs(t.amount) for t in items)})
        rows.append({"section": "DAILY ENDING BALANCE"})
        last = {}
        for t in tx:
            last[t.date] = t.balance
        for d, b in last.items():
            rows.append({"daily": d, "balance": b})
        return rows
    for k, t in enumerate(tx):
        first_of_day = k == 0 or tx[k - 1].date != t.date
        last_of_day = k == len(tx) - 1 or tx[k + 1].date != t.date
        rows.append({"t": t, "desc2": t.desc2, "show_date": first_of_day or tpl != "uk_daily",
                     "show_bal": (last_of_day if tpl == "uk_daily" else tpl == "uk_signed")})
    return rows


def header(pg: Page, st, page_no) -> float:
    y = pg.h - 18 * mm
    tpl = st["template"]
    pg.text(18, y, st["bank"], 13, bold=True)
    if tpl == "de_konto":
        pg.text(195, y, f"Kontoauszug {st['start'].month}/{st['end'].year}   Blatt {page_no}", 8, right=True)
        pg.text(18, y - 13, f"{st['holder'].title()}   IBAN {st['account_display']}   BIC RHTLDEM1XXX", 8)
        pg.text(18, y - 24, f"Zeitraum {st['start']:%d.%m.%Y} bis {st['end']:%d.%m.%Y}", 8)
    elif tpl == "us_checking":
        pg.text(195, y, f"Page {page_no}", 8, right=True)
        pg.text(18, y - 13, f"{st['holder']}    Account Number: {st['account_display']}", 8)
        pg.text(18, y - 24, f"{st['start']:%B %d, %Y} through {st['end']:%B %d, %Y}", 8)
    else:
        pg.text(195, y, f"Statement {page_no}", 8, right=True)
        pg.text(18, y - 13, f"{st['holder']}   Sort code {st['sort_code']}   Account number {st['account_display']}", 8)
        pg.text(18, y - 24, f"{st['start']:%d %B %Y} to {st['end']:%d %B %Y}", 8)
    return y - 40


def summary_box(pg: Page, st, y) -> float:
    tpl = st["template"]
    ins = sum(t.amount for t in st["txns"] if t.amount > 0)
    outs = -sum(t.amount for t in st["txns"] if t.amount < 0)
    c = pg.c
    c.setLineWidth(0.6)
    c.rect(18 * mm, y - 50, 120 * mm, 54)
    if tpl == "de_konto":
        lines = [(f"alter Kontostand vom {st['start'] - timedelta(days=1):%d.%m.%Y}", f_de(st["opening"]) + (" +" if st["opening"] >= 0 else " -")),
                 ("Summe Haben", f_de(ins)), ("Summe Soll", f_de(outs))]
    elif tpl == "us_checking":
        lines = [("Beginning Balance", f"${st['opening']:,.2f}"), ("Deposits and Additions", f"{ins:,.2f}"),
                 ("Withdrawals and Checks", f"-{outs:,.2f}"), ("Ending Balance", f"${st['closing']:,.2f}")]
    else:
        fmt = f_crdr if tpl == "uk_signed" else (lambda v: ("-" if v < 0 else "") + "£" + f_uk(v))
        lines = [(f"Balance on {st['start']:%d %B %Y}", fmt(st["opening"])), ("Money in", f"£{f_uk(ins)}"),
                 ("Money out", f"£{f_uk(outs)}"), (f"Balance on {st['end']:%d %B %Y}", fmt(st["closing"]))]
    pg.text(21, y - 6, "Account summary" if tpl != "de_konto" else "Übersicht", 9, bold=True)
    for k, (a, b) in enumerate(lines):
        pg.text(21, y - 18 - 9 * k, a, 8)
        pg.text(134, y - 18 - 9 * k, b, 8, right=True)
    # an interest-rate notice next to the summary: text that is not a transaction
    pg.text(144, y - 6, "Important information", 7, bold=True)
    pg.text(144, y - 16, "Overdraft rate 39.9% EAR (variable)" if tpl.startswith("uk") else
            ("Dispozins 11,25 % p.a." if tpl == "de_konto" else "Monthly service fee $12.00 waived"), 7)
    return y - 66


def column_heads(pg: Page, tpl, y) -> float:
    cols = {
        "uk_daily": [("Date", 18, False), ("Payment type and details", 36, False), ("Paid out", 145, True), ("Paid in", 170, True), ("Balance", 195, True)],
        "uk_signed": [("Date", 18, False), ("Description", 38, False), ("Amount (£)", 165, True), ("Balance (£)", 195, True)],
        "de_konto": [("Buchung", 18, False), ("Wert", 32, False), ("Vorgang / Buchungsinformation", 46, False), ("Soll EUR", 170, True), ("Haben EUR", 195, True)],
        "us_checking": [("Date", 18, False), ("Description", 34, False), ("Amount", 195, True)],
    }[tpl]
    for name, x, right in cols:
        pg.text(x, y, name, 8, bold=True, right=right)
    pg.c.line(18 * mm, y - 3, 196 * mm, y - 3)
    return y - 13


def draw_row(pg: Page, tpl, r, y) -> float:
    if "section" in r:
        pg.text(18, y - 3, r["section"], 9, bold=True)
        return y - 15
    if "total" in r:
        pg.text(34, y, r["total"], 8, bold=True)
        pg.text(195, y, f"${r['amount']:,.2f}", 8, bold=True, right=True)
        return y - 17
    if "daily" in r:
        pg.text(18, y, f"{r['daily']:%m/%d}", 8)
        pg.text(195, y, f"{r['balance']:,.2f}", 8, right=True)
        return y - 11
    t: Txn = r["t"]
    if tpl == "uk_daily":
        if r["show_date"]:
            pg.text(18, y, f"{t.date:%d %b}", 8)
        pg.text(36, y, t.desc, 8)
        pg.text(145 if t.amount < 0 else 170, y, f_uk(t.amount), 8, right=True)
        if r["show_bal"]:
            pg.text(195, y, ("-" if t.balance < 0 else "") + f_uk(t.balance), 8, right=True)
        x2 = 36
    elif tpl == "uk_signed":
        pg.text(18, y, f"{t.date:%d/%m/%y}", 8)
        pg.text(38, y, t.desc, 8)
        pg.text(165, y, ("-" if t.amount < 0 else "") + f_uk(t.amount), 8, right=True)
        pg.text(195, y, f_crdr(t.balance), 8, right=True)
        x2 = 38
    elif tpl == "de_konto":
        pg.text(18, y, f"{t.date:%d.%m.}", 8)
        pg.text(32, y, f"{t.date + timedelta(days=pg.rng.choice([0, 0, 1])):%d.%m.}", 8)
        pg.text(46, y, t.desc, 8)
        pg.text(170 if t.amount < 0 else 195, y, f_de(t.amount), 8, right=True)
        x2 = 46
    else:
        pg.text(18, y, f"{t.date:%m/%d}", 8)
        pg.text(34, y, t.desc, 8)
        pg.text(195, y, f"{abs(t.amount):,.2f}", 8, right=True)
        x2 = 34
    if r.get("desc2"):
        y -= 10
        pg.text(x2 + 3, y, t.desc2, 7)
    return y - 11


def _bal_before(rows, i):
    for r in reversed(rows[:i]):
        if "t" in r:
            return r["t"].balance
    return None


def carry_row(pg: Page, st, rows, i, y, brought: bool) -> float:
    tpl = st["template"]
    bal = _bal_before(rows, i)
    if bal is None:
        bal = st["opening"]
    if tpl == "de_konto":
        label = "Übertrag von Blatt" if brought else "Übertrag auf Blatt"
        pg.text(46, y, label, 8, bold=True)
        pg.text(195, y, f_de(bal) + (" +" if bal >= 0 else " -"), 8, bold=True, right=True)
    elif tpl == "uk_signed":
        pg.text(38, y, "Balance brought forward" if brought else "Balance carried forward", 8, bold=True)
        pg.text(195, y, f_crdr(bal), 8, bold=True, right=True)
    else:
        if brought:
            nxt = next(r["t"] for r in rows[i:] if "t" in r)
            pg.text(18, y, f"{nxt.date:%d %b}", 8)
        pg.text(36, y, "BALANCE BROUGHT FORWARD" if brought else "BALANCE CARRIED FORWARD", 8, bold=True)
        pg.text(195, y, ("-" if bal < 0 else "") + f_uk(bal), 8, bold=True, right=True)
    return y - 13


def closing(pg: Page, st, y) -> float:
    tpl = st["template"]
    pg.c.line(18 * mm, y + 4, 196 * mm, y + 4)
    if tpl == "de_konto":
        pg.text(46, y - 6, f"neuer Kontostand vom {st['end']:%d.%m.%Y}", 8, bold=True)
        pg.text(195, y - 6, f_de(st["closing"]) + (" +" if st["closing"] >= 0 else " -"), 8, bold=True, right=True)
    elif tpl == "uk_signed":
        pg.text(38, y - 6, "Balance carried forward", 8, bold=True)
        pg.text(195, y - 6, f_crdr(st["closing"]), 8, bold=True, right=True)
    elif tpl == "uk_daily":
        pg.text(36, y - 6, "BALANCE CARRIED FORWARD", 8, bold=True)
        pg.text(195, y - 6, ("-" if st["closing"] < 0 else "") + f_uk(st["closing"]), 8, bold=True, right=True)
    return y - 20


# ------------------------------------------------------------------ truth + suite

def random_statement(rng: random.Random, template: str) -> dict:
    cross_year = rng.random() < 0.35
    if cross_year:
        start = date(2025, 12, rng.randint(5, 20))
    else:
        start = date(2026, rng.randint(1, 10), 1) if template != "uk_daily" or rng.random() < 0.5 else date(2026, rng.randint(1, 10), rng.randint(2, 20))
    end = (start.replace(day=1) + timedelta(days=32)).replace(day=1) - timedelta(days=1) if start.day == 1 \
        else start + timedelta(days=rng.choice([29, 30]))
    opening = round(rng.uniform(80, 900) if template == "uk_signed" and rng.random() < 0.5 else rng.uniform(300, 6500), 2)
    n = rng.randint(35, 110)
    txns = make_txns(rng, template, start, end, n, opening)
    bank = rng.choice(BANKS[template])
    if template == "de_konto":
        digits = f"{rng.randint(10**19, 10**20 - 1)}"
        iban = "DE" + digits
        acct, display = iban, " ".join(iban[k:k + 4] for k in range(0, len(iban), 4))
    elif template == "us_checking":
        acct = f"{rng.randint(10**11, 10**12 - 1)}"
        display = acct
    else:
        acct = f"{rng.randint(10**7, 10**8 - 1)}"
        display = acct
    return {"template": template, "bank": bank, "holder": rng.choice(HOLDERS), "start": start, "end": end,
            "opening": opening, "closing": txns[-1].balance, "txns": txns, "account": acct,
            "account_display": display, "sort_code": f"{rng.randint(10, 99)}-{rng.randint(10, 99)}-{rng.randint(10, 99)}",
            "currency": {"de_konto": "EUR", "us_checking": "USD"}.get(template, "GBP"), "cross_year": cross_year}


def truth(st: dict) -> dict:
    has_bal = st["template"] in ("uk_daily", "uk_signed")
    rows = layout_rows(st, random.Random(0)) if st["template"] == "uk_daily" else None
    shown = {id(r["t"]): r["show_bal"] for r in rows if "t" in r} if rows else {}
    tx = []
    for t in st["txns"]:
        printed = has_bal and (shown.get(id(t), True))
        row = {"date": t.date.isoformat(), "description": t.full_desc(), "amount": t.amount,
               "balance": t.balance if printed else None}
        if t.desc2:
            row["description_main"] = t.desc  # either the first line or both lines counts as right
        tx.append(row)
    return {"account": {"bank_name": st["bank"], "account_number": st["account"], "currency": st["currency"],
                        "period_start": st["start"].isoformat(), "period_end": st["end"].isoformat(),
                        "opening_balance": st["opening"], "closing_balance": st["closing"]},
            "transactions": tx}


def build(out: Path, count: int, seed: int, prefix: str):
    from arena.generate_hard import bad_photo
    from arena.generate_invoices import scan_pages
    rng = random.Random(seed)
    out.mkdir(parents=True, exist_ok=True)
    metas = []
    for i in range(count):
        template = TEMPLATES[i % len(TEMPLATES)]
        variant = VARIANTS[(i // len(TEMPLATES)) % len(VARIANTS)]
        st = random_statement(rng, template)
        tid = f"{prefix}-{i + 1:03d}"
        td = out / tid
        if td.exists():
            shutil.rmtree(td)
        (td / "input").mkdir(parents=True)
        tmp = td / "_r.pdf"
        n_pages = render(st, tmp, rng)
        if variant == "pdf":
            name = "statement.pdf"
            shutil.move(tmp, td / "input" / name)
        else:
            pages = bad_photo(tmp, rng) if variant == "photo" else scan_pages(tmp, rng, dpi=rng.choice([110, 130]))
            tmp.unlink()
            name = "statement_photos.pdf" if variant == "photo" else "statement_scan.pdf"
            pages[0].save(td / "input" / name, save_all=True, append_images=pages[1:], resolution=100)
        (td / "expected.json").write_text(json.dumps(truth(st), indent=2, ensure_ascii=False))
        meta = {"id": tid, "template": template, "variant": variant, "difficulty": DIFFICULTY[variant],
                "input": f"input/{name}", "kind": "statement", "n_txns": len(st["txns"]), "pages": n_pages,
                "cross_year": st["cross_year"]}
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
