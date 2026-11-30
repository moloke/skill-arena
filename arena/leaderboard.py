"""Build the static leaderboard page from the registry + results.

    python -m arena.leaderboard                 # real results only
    python -m arena.leaderboard --demo          # include mock results, with a DEMO banner (never publish)

Writes site/index.html (self-contained).
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import re
from collections import Counter
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path

from arena.skills import CACHE, ROOT, load_registry

CAT = "invoice-extraction"


def _skill_text(entry: dict) -> str:
    d = next((CACHE / "skills").glob(f"{entry['id']}@*"), None)
    if not d:
        return ""
    f = next((p for p in d.iterdir() if p.name.lower() == "skill.md"), None)
    t = f.read_text(errors="ignore") if f else ""
    t = re.sub(r"^---.*?---", "", t, flags=re.S)
    return re.sub(r"\s+", " ", t.lower())


def find_duplicates(reg: list[dict]) -> dict[str, tuple[str, float]]:
    """Map id -> (id of the earliest-listed near-identical skill, text similarity), for similarity >= 0.95."""
    texts = {e["id"]: _skill_text(e) for e in reg}
    dup = {}
    ids = [e["id"] for e in reg]
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            if b in dup or not texts[a] or not texts[b]:
                continue
            sm = SequenceMatcher(None, texts[a], texts[b], autojunk=False)
            if sm.quick_ratio() > 0.95 and (ratio := sm.ratio()) >= 0.95:
                dup[b] = (dup[a][0] if a in dup else a, ratio)
    return dup


def field_accuracy(records: list[dict]) -> dict:
    """Share of runs that got each header field right, plus mean line-item score."""
    acc = {}
    for rec in records:
        for k, v in (rec.get("fields") or {}).items():
            acc.setdefault(k, []).append(v)
    out = {k: round(sum(v) / len(v), 4) for k, v in acc.items() if v}
    lines = [rec["lines"] for rec in records if rec.get("lines") is not None]
    if lines:
        out["line_items"] = round(sum(lines) / len(lines), 4)
    return out


FIXES = {
    "dup": "Listing one skill under several names splits installs and confuses people choosing. If yours is adapted, say how in the description; if it is a straight copy, credit the original.",
    "ext": "Agents can't use it without an account elsewhere, so we can't score it fairly. An offline fallback would let it compete.",
    "filename": "Rename skill.md to SKILL.md.",
    "description": "Add a one-line description that says when to use the skill. It is what the agent matches tasks against.",
    "name": "Add a name to the frontmatter.",
    "risk": "Say in SKILL.md what data leaves the machine and where it goes, and make that step opt-in.",
}


def auto_flags(e: dict, s: dict) -> list[dict]:
    """Flags from the automatic scan, worded as what the scan found (used only where no hand review exists)."""
    out = []
    if not e.get("runnable", True):
        out.append({"kind": "ext", "fix": FIXES["ext"], "text": e.get("notes") or "Needs an outside service"})
    for issue in s["structure_issues"]:
        text = ("Our scan found skill.md, not SKILL.md" if "lowercase" in issue
                else "Our scan found no usable description" if "description" in issue else "Our scan found no name")
        fix = FIXES["filename"] if "lowercase" in issue else FIXES["description"] if "description" in issue else FIXES["name"]
        out.append({"kind": "meta", "text": text, "fix": fix})
    for f in s["findings"]:
        if f["level"] in ("medium", "high"):
            out.append({"kind": "risk", "fix": FIXES["risk"], "evidence": f"in {f['file']}",
                        "text": "Our scan found: " + f["finding"].replace(" api", " API")})
    return out


def load_results(demo: bool, split_pref: str = "hidden-hard", model_pref: str | None = None) -> dict[str, dict]:
    """Result per skill for the board's split (and model, if given); real runs only unless demo."""
    out = {}
    base = ROOT / "results" / CAT
    for split in ([split_pref] if not demo else ("public", "hidden")):
        for model_dir in sorted((base / split).glob("*")) if (base / split).exists() else []:
            if model_pref and not demo and model_dir.name != model_pref:
                continue
            is_mock = model_dir.name.startswith("mock-")
            if is_mock and not demo:
                continue
            if demo and model_dir.name == "mock-truth":
                continue
            for f in model_dir.glob("*.json"):
                r = json.loads(f.read_text())
                s = r["summary"]
                out[r["skill"]["id"]] = {
                    "score": s["score"], "spread": s["score_spread"], "perfect": s["perfect_rate"],
                    "cost": s["cost_per_task_usd"], "secs": s["seconds_per_task"], "trigger": s["trigger_rate"],
                    "errors": s["error_rate"], "by_difficulty": s["by_difficulty"], "tasks": s["tasks"],
                    "repeats": s["repeats"], "split": split, "model": r.get("model") or model_dir.name,
                    "run_at": r["run_at"], "mock": is_mock,
                    "fields": field_accuracy(r["records"]),
                }
    return out


def thumbs() -> list[dict]:
    from pdf2image import convert_from_path
    from PIL import Image
    pub = ROOT / "categories" / CAT / "public-hard"
    picks = [("ph-001", "Digital PDF, deposit paid"), ("ph-002", "Phone photo, skewed and shadowed"), ("ph-005", "Scanned multi-page")]
    out = []
    for tid, label in picks:
        meta = json.loads((pub / tid / "meta.json").read_text())
        src = pub / tid / meta["input"]
        img = convert_from_path(str(src), dpi=50, first_page=1, last_page=1)[0] if src.suffix == ".pdf" else Image.open(src)
        img = img.convert("RGB")
        img.thumbnail((360, 420))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=70)
        out.append({"id": tid, "label": label, "difficulty": meta["difficulty"],
                    "src": "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()})
    return out


def suite_stats(split: str = "hidden-hard") -> dict:
    stats = {}
    pub = split.replace("hidden", "public")
    for key, base in (("public", ROOT / "categories" / CAT / pub), ("hidden", ROOT / "private" / CAT / split)):
        idx = base / "index.json"
        if idx.exists():
            tasks = json.loads(idx.read_text())["tasks"]
            stats[key] = {"count": len(tasks), "difficulty": Counter(t["difficulty"] for t in tasks),
                            "variant": Counter(t["variant"] for t in tasks),
                          "template": Counter(t["template"] for t in tasks)}
    return stats


def headline_stats(skills, results, alt, inv) -> dict:
    """Numbers the headline quotes, worked out here so the page only prints them."""
    out = {}
    base, abase = results.get("baseline-no-skill"), alt.get("baseline-no-skill")
    extras = []
    for s in skills:
        for res, b, model in ((s["result"], base, "sonnet"), (s["alt"], abase, "haiku")):
            if res and b and res.get("cost") and b.get("cost"):
                trig = res.get("trigger") if res is s["result"] else (alt.get(s["id"]) or {}).get("trigger")
                extras.append((res["cost"] / b["cost"] - 1, s["name"], (b.get("model") or model), trig or 0))
    if extras:
        e = max(extras, key=lambda x: x[0])
        unused = [x for x in extras if x[3] == 0]
        eu = max(unused, key=lambda x: x[0]) if unused else None
        out["max_extra"] = {"pct": round(e[0] * 100), "skill": e[1], "model": e[2], "trigger": e[3]}
        out["max_extra_unused"] = {"pct": round(eu[0] * 100), "skill": eu[1], "model": eu[2]} if eu else None
    if inv and abase:
        sc = [v["score"] for v in inv.values()]
        tr = [v["trigger"] or 0 for v in inv.values()]
        out["inv"] = {"n": len(inv), "best": max(sc), "worst": min(sc), "base": abase["score"],
                      "beat": sum(1 for x in sc if x > abase["score"] + 0.005),
                      "worse": sum(1 for x in sc if x < abase["score"] - 0.005),
                      "trigger_mean": sum(tr) / len(tr), "model": abase["model"],
                      "cost_extra_pct": round((sum(v["cost"] for v in inv.values()) / len(inv) / abase["cost"] - 1) * 100)}
        top = max(inv.items(), key=lambda kv: kv[1]["cost"])
        out["inv"]["max_cost"] = {"skill": next(x["name"] for x in skills if x["id"] == top[0]),
                                  "pct": round((top[1]["cost"] / abase["cost"] - 1) * 100)}
    return out


def run_facts(split: str) -> list[dict]:
    """Which models ran, in which mode, how often, and when: printed in the method section."""
    out = []
    base = ROOT / "results" / CAT / split
    n_runnable = sum(1 for e in load_registry(CAT) if e.get("runnable", True))
    for d in sorted(base.glob("claude-*")) if base.exists() else []:
        files = list(d.glob("*.json"))
        if not files or ("+invoked" in d.name and len(files) < n_runnable):
            continue
        rs = [json.loads(f.read_text()) for f in files]
        dates = sorted({r["run_at"][:10] for r in rs})
        out.append({"model": d.name.split("+")[0], "mode": "told to use the skill" if "+invoked" in d.name else "unprompted",
                    "entries": len(rs), "repeats": max(r["summary"]["repeats"] for r in rs),
                    "tasks": max(r["summary"]["tasks"] for r in rs), "dates": dates,
                    "runs": sum(r["summary"]["runs"] for r in rs)})
    return out


def meta_tags(data: dict, page_url: str | None) -> str:
    from html import escape
    st = data.get("stats") or {}
    title = "Skill Arena: do agent skills actually help?"
    if st.get("max_extra"):
        top = max(st["max_extra"]["pct"], ((st.get("inv") or {}).get("max_cost") or {}).get("pct", 0))
        desc = (f"We ran {sum(1 for x in data['skills'] if x['result'])} public invoice-extraction skills on hidden hard invoices. "
                f"None made Claude more accurate, even when it used them; skills added up to {top}% to cost per task.")
    else:
        desc = "Independent, hidden-test benchmarks for agent skills: accuracy, cost per task and whether agents actually use them."
    url = page_url or ""
    tags = [f'<meta name="description" content="{escape(desc)}">',
            '<meta property="og:type" content="website">',
            f'<meta property="og:title" content="{escape(title)}">',
            f'<meta property="og:description" content="{escape(desc)}">',
            '<meta name="twitter:card" content="summary_large_image">',
            '<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns=%27http://www.w3.org/2000/svg%27 viewBox=%270 0 32 32%27%3E%3Crect width=%2732%27 height=%2732%27 rx=%276%27 fill=%27%230b5d63%27/%3E%3Cpath d=%27M7 23h4V13H7zm7 0h4V8h-4zm7 0h4v-7h-4z%27 fill=%27white%27/%3E%3C/svg%3E">']
    if url.startswith("http"):
        tags += [f'<link rel="canonical" href="{escape(url)}">', f'<meta property="og:url" content="{escape(url)}">',
                 f'<meta property="og:image" content="{escape(url.rstrip("/") + "/og.png")}">',
                 '<meta property="og:image:width" content="1200">', '<meta property="og:image:height" content="630">']
    return "\n".join(tags)


def analytics_tag(goatcounter: str | None) -> str:
    """Privacy-friendly page and event counts (GoatCounter); off unless a site code is given."""
    if not goatcounter:
        return ""
    return (f'<script data-goatcounter="https://{goatcounter}.goatcounter.com/count" '
            'async src="https://gc.zgo.at/count.js"></script>')


def build(demo: bool, repo_url: str | None, page_url: str | None = None, split: str = "hidden-hard",
          model: str | None = "claude-sonnet-5-5", goatcounter: str | None = None) -> Path:
    cat = json.loads((ROOT / "categories" / CAT / "category.json").read_text())
    reg = load_registry(CAT, include_unrunnable=True)
    dups = find_duplicates(reg)
    results = load_results(demo, split, model)
    alt = {} if demo else load_results(False, split, "claude-haiku-5-5") if model != "claude-haiku-5-5" else {}
    inv = {} if demo else load_results(False, split, "claude-haiku-5-5+invoked")
    n_runnable = sum(1 for e in load_registry(CAT) if e.get("runnable", True))
    if len(inv) < n_runnable:  # never publish a half-finished pass
        inv = {}
    rv_path = ROOT / "skills" / f"{CAT}.reviews.json"
    rv = json.loads(rv_path.read_text()) if rv_path.exists() else {"skills": {}, "reviewed": None}
    reviews = rv["skills"]
    names = {e["id"]: e["name"] for e in reg}
    skills = []
    for e in reg:
        s = e["scan"]
        flags = []
        if e["id"] in dups:
            orig, ratio = dups[e["id"]]
            owner = next(x["repo"] for x in reg if x["id"] == orig).split("/")[0]
            flags.append({"kind": "dup", "fix": FIXES["dup"], "checked": True,
                          "evidence": f"SKILL.md text is {ratio * 100:.1f}% identical to {owner}'s, compared after removing frontmatter",
                          "text": f"Copy of {names[orig]} by {owner}: {ratio * 100:.0f}% identical text"})
        if e["id"] in reviews:  # hand-checked verdicts replace the automatic scan's flags
            flags += [dict(f, checked=True) for f in reviews[e["id"]]["flags"]]
        else:
            flags += auto_flags(e, s)
        skills.append({"id": e["id"], "name": e["name"], "repo": e["repo"], "url": e["source_url"],
                       "install": e.get("install", ""), "runnable": e.get("runnable", True), "notes": e.get("notes", ""),
                       "tokens": s["approx_tokens"], "scripts": s["scripts"], "risk": s["risk"],
                       "flags": flags, "commit": e["commit"][:7], "dup_of": dups.get(e["id"], (None,))[0],
                       "alt": ({"model": alt[e["id"]]["model"], "score": alt[e["id"]]["score"], "cost": alt[e["id"]]["cost"]}
                               if e["id"] in alt else None),
                       "inv": ({"score": inv[e["id"]]["score"], "cost": inv[e["id"]]["cost"], "trigger": inv[e["id"]]["trigger"]}
                               if e["id"] in inv else None),
                       "result": results.get(e["id"])})
    st = suite_stats(split)
    data = {
        "category": {"name": cat["name"], "summary": cat["summary"], "version": cat["version"]},
        "suite": {k: {"count": v["count"], "difficulty": dict(v["difficulty"]), "variant": dict(v["variant"]),
                       "template": dict(v["template"])} for k, v in st.items()},
        "baseline": results.get("baseline-no-skill"),
        "alt_baseline": alt.get("baseline-no-skill"),
        "skills": skills, "demo": demo, "repo_url": repo_url, "page_url": page_url, "reviewed": rv.get("reviewed"),
        "stats": headline_stats(skills, results, alt, inv),
        "runs": run_facts(split),
        "generated": datetime.now(timezone.utc).strftime("%-d %b %Y"),
        "thumbs": thumbs(),
    }
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html = (ROOT / "arena" / "site_template.html").read_text().replace("__DATA__", blob)
    html = html.replace("__META__", meta_tags(data, page_url)).replace("__ANALYTICS__", analytics_tag(goatcounter))
    out = ROOT / "site" / ("demo.html" if demo else "index.html")
    out.parent.mkdir(exist_ok=True)
    out.write_text(html)
    print(f"wrote {out} ({len(html) // 1024} KB, {sum(1 for s in skills if s['result'])} scored)")
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--repo-url", default="https://github.com/moloke/skill-arena")
    ap.add_argument("--split", default="hidden-hard")
    ap.add_argument("--goatcounter", default="skillarena", help="GoatCounter site code, e.g. skillarena (enables analytics)")
    ap.add_argument("--model", default="claude-sonnet-5-5")
    ap.add_argument("--page-url", default="https://moloke.github.io/skill-arena/",
                    help="public URL of the leaderboard, used for share links")
    a = ap.parse_args()
    build(a.demo, a.repo_url, a.page_url, a.split, a.model, a.goatcounter)
