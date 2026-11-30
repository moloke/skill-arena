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


def find_duplicates(reg: list[dict]) -> dict[str, str]:
    """Map id -> id of the earliest-listed near-identical skill (SKILL.md body similarity >= 0.95)."""
    texts = {e["id"]: _skill_text(e) for e in reg}
    dup = {}
    ids = [e["id"] for e in reg]
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            if b in dup or not texts[a] or not texts[b]:
                continue
            sm = SequenceMatcher(None, texts[a], texts[b], autojunk=False)
            if sm.quick_ratio() > 0.95 and sm.ratio() >= 0.95:
                dup[b] = dup.get(a, a)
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


def build(demo: bool, repo_url: str | None, page_url: str | None = None, split: str = "hidden-hard",
          model: str | None = "claude-sonnet-5-5") -> Path:
    cat = json.loads((ROOT / "categories" / CAT / "category.json").read_text())
    reg = load_registry(CAT, include_unrunnable=True)
    dups = find_duplicates(reg)
    results = load_results(demo, split, model)
    alt = {} if demo else load_results(False, split, "claude-haiku-5-5") if model != "claude-haiku-5-5" else {}
    names = {e["id"]: e["name"] for e in reg}
    skills = []
    for e in reg:
        s = e["scan"]
        flags = []
        if e["id"] in dups:
            flags.append({"kind": "dup", "fix": FIXES["dup"], "text": f"Copy of {names[dups[e['id']]]} ({reg[[x['id'] for x in reg].index(dups[e['id']])]['repo'].split('/')[0]})"})
        if not e.get("runnable", True):
            flags.append({"kind": "ext", "fix": FIXES["ext"], "text": e.get("notes") or "Needs an external service"})
        for issue in s["structure_issues"]:
            text = ("Named skill.md, not SKILL.md, so Claude Code may not load it" if "lowercase" in issue
                    else issue.replace("frontmatter missing description", "No usable description, so the agent can’t match it")
                    .replace("frontmatter missing name", "No name in frontmatter"))
            fix = FIXES["filename"] if "lowercase" in issue else FIXES["description"] if "description" in issue else FIXES["name"]
            flags.append({"kind": "meta", "text": text, "fix": fix})
        for f in s["findings"]:
            if f["level"] in ("medium", "high"):
                flags.append({"kind": "risk", "fix": FIXES["risk"], "text": f["finding"][0].upper() + f["finding"][1:].replace(" api", " API")})
        skills.append({"id": e["id"], "name": e["name"], "repo": e["repo"], "url": e["source_url"],
                       "install": e.get("install", ""), "runnable": e.get("runnable", True), "notes": e.get("notes", ""),
                       "tokens": s["approx_tokens"], "scripts": s["scripts"], "risk": s["risk"],
                       "flags": flags, "commit": e["commit"][:7], "dup_of": dups.get(e["id"]),
                       "alt": ({"model": alt[e["id"]]["model"], "score": alt[e["id"]]["score"], "cost": alt[e["id"]]["cost"]}
                               if e["id"] in alt else None),
                       "result": results.get(e["id"])})
    st = suite_stats(split)
    data = {
        "category": {"name": cat["name"], "summary": cat["summary"], "version": cat["version"]},
        "suite": {k: {"count": v["count"], "difficulty": dict(v["difficulty"]), "variant": dict(v["variant"]),
                       "template": dict(v["template"])} for k, v in st.items()},
        "baseline": results.get("baseline-no-skill"),
        "alt_baseline": alt.get("baseline-no-skill"),
        "skills": skills, "demo": demo, "repo_url": repo_url, "page_url": page_url,
        "generated": datetime.now(timezone.utc).strftime("%-d %b %Y"),
        "thumbs": thumbs(),
    }
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html = (ROOT / "arena" / "site_template.html").read_text().replace("__DATA__", blob)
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
    ap.add_argument("--model", default="claude-sonnet-5-5")
    ap.add_argument("--page-url", default="https://claude.ai/artifact/HqDQHYJLQJBf7257K5HXr3",
                    help="public URL of the leaderboard, used for share links")
    a = ap.parse_args()
    build(a.demo, a.repo_url, a.page_url, a.split, a.model)
