"""Quick difficulty probes for candidate categories: does Claude with NO skill struggle?

Each probe has a generator (documents + exact answers), a prompt and a grader.
Run:  python -m arena.probes --category charts --count 15 --model claude-sonnet-5-5
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
import shutil
import statistics
import subprocess
import tempfile
from datetime import date, timedelta
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROBES = ROOT / "private" / "probes"


# ------------------------------------------------------------------ 1. chart reading

def gen_charts(out: Path, n: int, seed: int):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    rng = random.Random(seed)
    cats = [["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
            ["North", "South", "East", "West", "Central", "Online"],
            ["Q1 2025", "Q2 2025", "Q3 2025", "Q4 2025", "Q1 2026", "Q2 2026", "Q3 2026"]]
    for i in range(n):
        labels = rng.choice(cats)[: rng.randint(5, 12)]
        kind = rng.choice(["bar", "line", "grouped", "hbar"])
        n_series = 2 if kind in ("grouped", "line") and rng.random() < 0.7 else 1
        scale = rng.choice([10, 100, 1000, 25000])
        series = []
        for s in range(n_series):
            vals = [round(rng.uniform(0.15, 1.0) * scale, 1 if scale < 1000 else 0) for _ in labels]
            series.append({"name": ["Revenue", "Costs", "Units", "Visitors"][s + rng.randint(0, 1)] if n_series > 1 else "Value",
                           "values": [{"label": l, "value": v} for l, v in zip(labels, vals)]})
        fig, ax = plt.subplots(figsize=(8, 4.5), dpi=rng.choice([80, 100]))
        import numpy as np
        x = np.arange(len(labels))
        w = 0.8 / n_series
        for k, s in enumerate(series):
            v = [p["value"] for p in s["values"]]
            if kind == "line":
                ax.plot(labels, v, marker="o", label=s["name"])
            elif kind == "hbar":
                ax.barh(x + k * w, v, height=w, label=s["name"])
            else:
                ax.bar(x + k * w - (0.8 - w) / 2, v, width=w, label=s["name"])
        if kind == "hbar":
            ax.set_yticks(x, labels)
        elif kind != "line":
            ax.set_xticks(x, labels)
        ax.grid(axis="x" if kind == "hbar" else "y", alpha=0.3)
        if n_series > 1:
            ax.legend()
        ax.set_title(rng.choice(["Monthly performance", "Results by region", "Quarterly totals"]))
        td = out / f"c-{i + 1:03d}"
        (td / "input").mkdir(parents=True, exist_ok=True)
        fig.tight_layout()
        fig.savefig(td / "input" / "chart.png")
        plt.close(fig)
        (td / "expected.json").write_text(json.dumps({"series": series}, indent=2))
        (td / "meta.json").write_text(json.dumps({"id": td.name, "kind": kind, "input": "input/chart.png", "scale": scale}))


def prompt_charts(meta):
    return ("Read the chart image at `input/chart.png` and write the exact data it shows to `output.json` as "
            '{"series": [{"name": <legend name, or "Value" if there is one series>, "values": [{"label": <category>, "value": <number>}]}]}. '
            "Give your best numeric estimate for every point. Do not ask questions; write the file.")


def grade_charts(task: Path, wd: Path, tol_share: float = 0.02) -> float:
    exp = json.loads((task / "expected.json").read_text())
    meta = json.loads((task / "meta.json").read_text())
    try:
        got = json.loads((wd / "output.json").read_text())
    except Exception:  # noqa: BLE001
        return 0.0
    tol = tol_share * meta["scale"]  # within this share of the axis scale
    pts, ok = 0, 0
    got_series = got.get("series", []) if isinstance(got, dict) else []
    for k, s in enumerate(exp["series"]):
        cand = got_series[k] if k < len(got_series) else {}
        gv = {str(p.get("label")).strip().lower(): p.get("value") for p in cand.get("values", []) if isinstance(p, dict)}
        for p in s["values"]:
            pts += 1
            v = gv.get(p["label"].lower())
            try:
                ok += abs(float(v) - p["value"]) <= tol
            except (TypeError, ValueError):
                pass
    return ok / pts if pts else 0.0


# ------------------------------------------------------------------ 2. long bank statements

MERCHANTS = ["TESCO STORES 3021", "AMAZON MKTPLACE", "TFL TRAVEL CH", "COSTA COFFEE", "SAINSBURYS S/MKT", "PAYPAL *EBAY",
             "UBER *TRIP", "DIRECT DEBIT BRITISH GAS", "STANDING ORDER RENT", "CARD PAYMENT SHELL", "NETFLIX.COM",
             "BOOTS 1123", "ARGOS LTD", "DELIVEROO", "THAMES WATER DD", "COUNCIL TAX DD", "PRET A MANGER", "SPOTIFY"]


def gen_statements(out: Path, n: int, seed: int):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas
    from arena.generate_hard import bad_photo
    rng = random.Random(seed)
    for i in range(n):
        start = date(2026, rng.randint(1, 9), 1)
        bal = round(rng.uniform(300, 4000), 2)
        rows, d = [], start
        for _ in range(rng.randint(60, 100)):
            d += timedelta(days=rng.choice([0, 0, 1, 1, 2]))
            if rng.random() < 0.12:
                desc, amt = rng.choice(["SALARY ACME LTD", "TRANSFER FROM SAVINGS", "REFUND AMAZON"]), round(rng.uniform(20, 2800), 2)
            else:
                desc, amt = rng.choice(MERCHANTS), -round(rng.uniform(1.5, 240), 2)
            bal = round(bal + amt, 2)
            rows.append({"date": d.isoformat(), "description": desc, "amount": amt, "balance": bal})
        td = out / f"s-{i + 1:03d}"
        (td / "input").mkdir(parents=True, exist_ok=True)
        pdf = td / "_r.pdf"
        c = canvas.Canvas(str(pdf), pagesize=A4)
        w, h = A4
        per = rng.choice([28, 32, 36])
        for p in range(0, len(rows), per):
            y = h - 20 * mm
            c.setFont("Helvetica-Bold", 12)
            c.drawString(18 * mm, y, "Peterborough Building Society · Current account statement")
            c.setFont("Helvetica", 8)
            c.drawString(18 * mm, y - 12, f"Sort code 40-11-62 · Account 3172{rng.randint(1000, 9999)} · page {p // per + 1}")
            y -= 34
            for col, x in (("Date", 18), ("Description", 40), ("Paid out", 125), ("Paid in", 150), ("Balance", 178)):
                c.drawString(x * mm, y, col)
            y -= 12
            for r in rows[p:p + per]:
                c.drawString(18 * mm, y, date.fromisoformat(r["date"]).strftime("%d %b %y"))
                c.drawString(40 * mm, y, r["description"])
                c.drawRightString(143 * mm, y, f"{-r['amount']:,.2f}" if r["amount"] < 0 else "")
                c.drawRightString(168 * mm, y, f"{r['amount']:,.2f}" if r["amount"] > 0 else "")
                c.drawRightString(195 * mm, y, f"{r['balance']:,.2f}")
                y -= 11
            c.showPage()
        c.save()
        pages = bad_photo(pdf, rng)
        pdf.unlink()
        pages[0].save(td / "input" / "statement.pdf", save_all=True, append_images=pages[1:], resolution=100)
        (td / "expected.json").write_text(json.dumps({"transactions": rows}, indent=2))
        (td / "meta.json").write_text(json.dumps({"id": td.name, "rows": len(rows), "input": "input/statement.pdf"}))


def prompt_statements(meta):
    return ("The file `input/statement.pdf` is a scanned bank statement. Extract EVERY transaction to `output.json` as "
            '{"transactions": [{"date": "YYYY-MM-DD", "description": str, "amount": number (negative for money out), "balance": number}]} '
            "in statement order. Do not ask questions; write the file.")


def grade_statements(task: Path, wd: Path) -> float:
    exp = json.loads((task / "expected.json").read_text())["transactions"]
    try:
        got = json.loads((wd / "output.json").read_text())["transactions"]
    except Exception:  # noqa: BLE001
        return 0.0
    used, hit = set(), 0.0
    for e in exp:
        for j, g in enumerate(got):
            if j in used or not isinstance(g, dict):
                continue
            try:
                same = (str(g.get("date")) == e["date"] and abs(float(g.get("amount")) - e["amount"]) < 0.006
                        and abs(float(g.get("balance")) - e["balance"]) < 0.006)
            except (TypeError, ValueError):
                same = False
            if same:
                used.add(j)
                hit += 1 if SequenceMatcher(None, str(g.get("description", "")).upper(), e["description"]).ratio() > 0.8 else 0.75
                break
    return hit / max(len(exp), len(got))


# ------------------------------------------------------------------ 3. spreadsheet models

def gen_sheets(out: Path, n: int, seed: int):
    rng = random.Random(seed)
    for i in range(n):
        rev0 = rng.choice([12000, 25000, 48000, 90000])
        g = rng.choice([0.02, 0.035, 0.05, 0.08])
        cost = rng.choice([0.55, 0.6, 0.68])
        fixed = rng.choice([3000, 5500, 8000])
        hire_m, hire_cost = rng.randint(4, 9), rng.choice([2500, 4000])
        tax = rng.choice([0.19, 0.25])
        rows, total = [], 0.0
        for m in range(1, 13):
            rev = rev0 * (1 + g) ** (m - 1)
            costs = rev * cost + fixed + (hire_cost if m >= hire_m else 0)
            pre = rev - costs
            t = max(pre, 0) * tax
            prof = pre - t
            total += prof
            rows.append({"month": m, "revenue": rev, "costs": costs, "tax": t, "profit": prof})
        spec = f"""Build `model.xlsx` with two sheets.

Sheet "Inputs": B1 = starting monthly revenue {rev0}; B2 = monthly revenue growth {g}; B3 = variable cost as a share of revenue {cost};
B4 = fixed monthly cost {fixed}; B5 = month a new hire starts {hire_m}; B6 = the hire's monthly cost {hire_cost}; B7 = tax rate {tax}.
Put a label for each input in column A.

Sheet "Projection": row 1 headers Month, Revenue, Costs, Tax, Profit in A1:E1. Rows 2-13 are months 1-12.
Revenue grows by the growth rate each month from the starting revenue. Costs = variable cost share of revenue + fixed cost,
plus the hire's cost from the hire month onwards. Tax = tax rate x pre-tax profit, but only when pre-tax profit is positive (otherwise 0).
Profit = revenue - costs - tax. E14 = total profit for the year.

Every number in Projection must be a formula that refers to the Inputs sheet (no typed values), so the model updates when an input changes."""
        td = out / f"x-{i + 1:03d}"
        (td / "input").mkdir(parents=True, exist_ok=True)
        (td / "input" / "spec.md").write_text(spec)
        (td / "expected.json").write_text(json.dumps({"rows": rows, "total": total}, indent=2))
        (td / "meta.json").write_text(json.dumps({"id": td.name, "input": "input/spec.md", "rev0": rev0}))


def prompt_sheets(meta):
    return "Follow the spec in `input/spec.md` exactly and save the workbook as `model.xlsx` in the current directory. Do not ask questions."


def _recalc(xlsx: Path) -> Path | None:
    outdir = Path(tempfile.mkdtemp())
    try:
        subprocess.run(["soffice", "--headless", "--calc", "--convert-to", "xlsx", "--outdir", str(outdir), str(xlsx)],
                       capture_output=True, timeout=120, check=True)
        res = outdir / xlsx.name
        return res if res.exists() else None
    except Exception:  # noqa: BLE001
        return None


def grade_sheets(task: Path, wd: Path) -> float:
    import openpyxl
    exp = json.loads((task / "expected.json").read_text())
    x = wd / "model.xlsx"
    if not x.exists():
        return 0.0
    try:
        wf = openpyxl.load_workbook(x)  # formulas
        rc = _recalc(x)
        wv = openpyxl.load_workbook(rc, data_only=True) if rc else None
        pf, pv = wf["Projection"], (wv["Projection"] if wv else None)
    except Exception:  # noqa: BLE001
        return 0.0
    checks, ok = 0, 0
    for r, row in enumerate(exp["rows"], start=2):
        for col, key in zip("BCDE", ("revenue", "costs", "tax", "profit")):
            checks += 2
            f = pf[f"{col}{r}"].value
            ok += isinstance(f, str) and f.startswith("=")
            try:
                ok += pv is not None and abs(float(pv[f"{col}{r}"].value) - row[key]) <= max(0.01, abs(row[key]) * 1e-6)
            except (TypeError, ValueError):
                pass
    checks += 2
    ok += isinstance(pf["E14"].value, str) and str(pf["E14"].value).startswith("=")
    try:
        ok += pv is not None and abs(float(pv["E14"].value) - exp["total"]) <= 0.05
    except (TypeError, ValueError):
        pass
    # does it actually update? change an input and recalc
    try:
        wf["Inputs"]["B1"].value = float(wf["Inputs"]["B1"].value) * 2
        tmp = wd / "model_changed.xlsx"
        wf.save(tmp)
        rc2 = _recalc(tmp)
        v2 = openpyxl.load_workbook(rc2, data_only=True)["Projection"]["B2"].value if rc2 else None
        checks += 4
        ok += 4 * (v2 is not None and abs(float(v2) - 2 * exp["rows"][0]["revenue"]) < 0.01)
    except Exception:  # noqa: BLE001
        checks += 4
    return ok / checks


CATS = {
    "charts": (gen_charts, prompt_charts, grade_charts),
    "statements": (gen_statements, prompt_statements, grade_statements),
    "sheets": (gen_sheets, prompt_sheets, grade_sheets),
    "charts_tight": (gen_charts, prompt_charts, lambda t, wd: grade_charts(t, wd, 0.005)),
}
DATA_DIR = {"charts_tight": "charts"}


async def run(args):
    from arena import harness as H
    gen, prompt_fn, grade_fn = CATS[args.category]
    base = PROBES / DATA_DIR.get(args.category, args.category)
    if not base.exists():
        gen(base, args.count, args.seed)
    tasks = sorted(p for p in base.iterdir() if p.is_dir())[: args.count]
    sem = asyncio.Semaphore(args.concurrency)
    skill, skill_dir = None, None
    if args.skill:
        from arena.skills import load_registry, materialise
        skill = next(e for e in load_registry("invoice-extraction") if e["id"] == args.skill)
        skill_dir = materialise(skill)

    async def one(t):
        async with sem:
            meta = json.loads((t / "meta.json").read_text())
            runs = Path("/home/claude/arena-runs")
            runs.mkdir(exist_ok=True)
            wd = Path(tempfile.mkdtemp(prefix="probe-", dir=runs))
            shutil.copytree(t / "input", wd / "input")
            (wd / ".home").mkdir()
            prompt = prompt_fn(meta)
            if skill_dir:
                shutil.copytree(skill_dir, wd / ".claude" / "skills" / skill["skill_name"], ignore=shutil.ignore_patterns(".git"))
                prompt += f" Use the {skill['skill_name']} skill for this."
            try:
                info = await H.run_claude(wd, prompt, skill["skill_name"] if skill_dir else None, args.model, args.budget, 40)
            except SystemExit:
                raise
            except Exception as e:  # noqa: BLE001
                info = {"cost_usd": None, "agent_error": str(e)[:120]}
            sc = grade_fn(t, wd)
            print(f"  {args.category} {t.name} {args.model} score={sc:.3f} cost={info.get('cost_usd')}", flush=True)
            shutil.rmtree(wd, ignore_errors=True)
            return {"task": t.name, "score": sc, "cost": info.get("cost_usd"), "error": info.get("agent_error"),
                    "triggered": info.get("triggered")}

    recs = await asyncio.gather(*[one(t) for t in tasks])
    costs = [r["cost"] for r in recs if r["cost"] is not None]
    summ = {"category": args.category, "model": args.model, "skill": args.skill, "tasks": len(recs),
            "score": round(statistics.mean(r["score"] for r in recs), 4),
            "perfect": round(sum(r["score"] > 0.999 for r in recs) / len(recs), 4),
            "min": round(min(r["score"] for r in recs), 4),
            "cost_per_task": round(statistics.mean(costs), 4) if costs else None, "records": recs}
    out = ROOT / "results" / "probes" / f"{args.category}__{args.model}{'__' + args.skill if args.skill else ''}{'__' + args.tag if args.tag else ''}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(summ, indent=2))
    print(f"== {args.category} {args.model}: score {summ['score']:.3f}, perfect {summ['perfect']:.0%}, "
          f"min {summ['min']:.2f}, ${summ['cost_per_task']}/task")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--category", choices=list(CATS), required=True)
    ap.add_argument("--count", type=int, default=15)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--model", default="claude-sonnet-5-5")
    ap.add_argument("--concurrency", type=int, default=6)
    ap.add_argument("--budget", type=float, default=0.75)
    ap.add_argument("--tag", help="suffix for the results file, e.g. r2 for a repeat")
    ap.add_argument("--skill", help="skill id from the invoice registry; installed and named in the prompt")
    asyncio.run(run(ap.parse_args()))
