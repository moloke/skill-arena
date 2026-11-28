"""Deterministic grader for the invoice-extraction category.

score = header_weight * mean(header field scores) + line_items_weight * line-item score

Header fields are scored 0/1 after light normalisation (case, punctuation,
legal suffixes, ISO dates, numeric tolerance). Line items are matched one-to-one
and scored per field; extra or missing items lower the score.
"""
from __future__ import annotations

import json
import re
import unicodedata
from datetime import date
from difflib import SequenceMatcher
from pathlib import Path

LEGAL = {"ltd", "limited", "llp", "llc", "inc", "co", "gmbh", "sarl", "bv", "sl", "plc"}


def _norm_text(s) -> str:
    if s is None:
        return ""
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9 ]+", " ", s.lower())
    return " ".join(t for t in s.split() if t not in LEGAL)


def sim(a, b) -> float:
    a, b = _norm_text(a), _norm_text(b)
    if not a and not b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


def _num(x):
    if isinstance(x, bool):
        return None
    if isinstance(x, (int, float)):
        return float(x)
    if isinstance(x, str):
        s = re.sub(r"[^\d.\-]", "", x.replace(",", ""))
        try:
            return float(s)
        except ValueError:
            return None
    return None


def num_eq(a, b, tol: float) -> bool:
    a, b = _num(a), _num(b)
    return a is not None and b is not None and abs(a - b) <= tol


def _iso(x):
    if x is None:
        return None
    m = re.match(r"^\s*(\d{4})-(\d{2})-(\d{2})", str(x))
    if not m:
        return "INVALID"
    try:
        return date(int(m[1]), int(m[2]), int(m[3])).isoformat()
    except ValueError:
        return "INVALID"


def _docnum(x):
    if x is None:
        return ""
    s = str(x).strip().lower()
    s = re.sub(r"^(no\.|no |nr\.|number)\s*[:.]?\s*", "", s)
    return re.sub(r"[\s#]", "", s)


def score_field(name: str, exp, got, tol: float) -> float:
    if name == "vendor_name":
        return 1.0 if sim(exp, got) >= 0.9 else 0.0
    if name == "document_number":
        if exp is None:
            return 1.0 if got in (None, "", "null") else 0.0
        return 1.0 if _docnum(exp) == _docnum(got) else 0.0
    if name in ("issue_date", "due_date"):
        if exp is None:
            return 1.0 if got in (None, "", "null") else 0.0
        return 1.0 if _iso(got) == exp else 0.0
    if name == "currency":
        return 1.0 if isinstance(got, str) and got.strip().upper() == exp else 0.0
    return 1.0 if num_eq(exp, got, tol) else 0.0


def _item_score(e: dict, g: dict, tol: float) -> float:
    parts = [
        1.0 if sim(e["description"], g.get("description")) >= 0.8 else 0.0,
        1.0 if num_eq(e["quantity"], g.get("quantity"), 1e-6) else 0.0,
        1.0 if num_eq(e["unit_price"], g.get("unit_price"), tol) else 0.0,
        1.0 if num_eq(e["amount"], g.get("amount"), tol) else 0.0,
    ]
    return sum(parts) / 4


def score_lines(exp: list, got, tol: float) -> tuple[float, dict]:
    if not isinstance(got, list):
        return 0.0, {"matched": 0, "expected": len(exp), "got": 0}
    got = [g for g in got if isinstance(g, dict)]
    pairs = []
    for i, e in enumerate(exp):
        for j, g in enumerate(got):
            pairs.append((_item_score(e, g, tol), i, j))
    pairs.sort(reverse=True)
    used_e, used_g, total = set(), set(), 0.0
    for s, i, j in pairs:
        if i in used_e or j in used_g or s == 0:
            continue
        used_e.add(i)
        used_g.add(j)
        total += s
    denom = max(len(exp), len(got)) or 1
    return total / denom, {"matched": len(used_e), "expected": len(exp), "got": len(got)}


def grade(expected: dict, output_path: Path, config: dict) -> dict:
    sc = config["scoring"]
    tol = sc["numeric_tolerance"]
    if not output_path.exists():
        return {"score": 0.0, "error": "no output.json written", "fields": {}, "lines": None}
    try:
        got = json.loads(output_path.read_text())
    except Exception as e:  # noqa: BLE001
        return {"score": 0.0, "error": f"invalid JSON: {e.__class__.__name__}", "fields": {}, "lines": None}
    if not isinstance(got, dict):
        return {"score": 0.0, "error": "top-level JSON is not an object", "fields": {}, "lines": None}
    fields = {f: score_field(f, expected[f], got.get(f), tol) for f in sc["header_fields"]}
    header = sum(fields.values()) / len(fields)
    lines, line_info = score_lines(expected["line_items"], got.get("line_items"), tol)
    score = sc["header_weight"] * header + sc["line_items_weight"] * lines
    return {"score": round(score, 4), "header": round(header, 4), "lines": round(lines, 4),
            "line_info": line_info, "fields": fields, "perfect": score > 0.9999, "error": None}


if __name__ == "__main__":
    import sys
    cfg = json.loads(Path(sys.argv[1]).read_text())
    exp = json.loads(Path(sys.argv[2]).read_text())
    print(json.dumps(grade(exp, Path(sys.argv[3]), cfg), indent=2))
