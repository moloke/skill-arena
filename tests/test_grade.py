import copy
import json
from pathlib import Path

from arena.grade import grade

ROOT = Path(__file__).resolve().parents[1]
CAT = ROOT / "categories" / "invoice-extraction"
CFG = json.loads((CAT / "category.json").read_text())


def _tasks():
    return sorted(p for p in (CAT / "public").iterdir() if p.is_dir())


def _write(tmp_path, obj):
    p = tmp_path / "output.json"
    p.write_text(json.dumps(obj) if not isinstance(obj, str) else obj)
    return p


def test_ground_truth_scores_perfect(tmp_path):
    for t in _tasks():
        exp = json.loads((t / "expected.json").read_text())
        r = grade(exp, _write(tmp_path, exp), CFG)
        assert r["score"] == 1.0, (t.name, r)


def test_missing_and_invalid_output(tmp_path):
    exp = json.loads((_tasks()[0] / "expected.json").read_text())
    assert grade(exp, tmp_path / "nope.json", CFG)["score"] == 0
    assert grade(exp, _write(tmp_path, "{not json"), CFG)["score"] == 0


def test_normalisation_is_forgiving_but_not_lax(tmp_path):
    exp = json.loads((_tasks()[0] / "expected.json").read_text())
    got = copy.deepcopy(exp)
    got["vendor_name"] = exp["vendor_name"].upper().replace(" Ltd", "")
    got["currency"] = exp["currency"].lower()
    got["total"] = str(exp["total"])
    if exp["document_number"]:
        got["document_number"] = "No. " + exp["document_number"]
    assert grade(exp, _write(tmp_path, got), CFG)["score"] == 1.0
    got["total"] = exp["total"] + 1
    r = grade(exp, _write(tmp_path, got), CFG)
    assert r["fields"]["total"] == 0 and r["score"] < 1


def test_line_items_penalise_missing_and_extra(tmp_path):
    t = next(t for t in _tasks() if len(json.loads((t / "expected.json").read_text())["line_items"]) >= 3)
    exp = json.loads((t / "expected.json").read_text())
    fewer = copy.deepcopy(exp)
    fewer["line_items"] = fewer["line_items"][:-1]
    more = copy.deepcopy(exp)
    more["line_items"].append({"description": "Mystery", "quantity": 1, "unit_price": 1, "amount": 1})
    assert grade(exp, _write(tmp_path, fewer), CFG)["lines"] < 1
    assert grade(exp, _write(tmp_path, more), CFG)["lines"] < 1


def test_wrong_date_format_fails(tmp_path):
    exp = json.loads((_tasks()[0] / "expected.json").read_text())
    got = copy.deepcopy(exp)
    y, m, d = exp["issue_date"].split("-")
    got["issue_date"] = f"{d}/{m}/{y}"
    assert grade(exp, _write(tmp_path, got), CFG)["fields"]["issue_date"] == 0


def test_statement_grader_counts_missing_and_extra_rows(tmp_path):
    import copy
    from arena.grade import grade
    cfg = json.loads((ROOT / "categories" / "bank-statements" / "category.json").read_text())
    task = sorted((ROOT / "categories" / "bank-statements" / "public").glob("sp-*"))[0]
    exp = json.loads((task / "expected.json").read_text())
    out = tmp_path / "output.json"
    out.write_text(json.dumps(exp))
    assert grade(exp, out, cfg)["perfect"]
    got = copy.deepcopy(exp)
    got["transactions"].pop()
    got["transactions"].append({"date": exp["account"]["period_start"], "description": "BALANCE BROUGHT FORWARD",
                                "amount": exp["account"]["opening_balance"], "balance": exp["account"]["opening_balance"]})
    out.write_text(json.dumps(got))
    g = grade(exp, out, cfg)
    n = len(exp["transactions"])
    assert g["line_info"]["matched"] == n - 1 and abs(g["lines"] - (n - 1) / n) < 1e-3
    # wrapped descriptions: the first line alone is accepted
    got = copy.deepcopy(exp)
    for t in got["transactions"]:
        t["description"] = t.get("description_main", t["description"])
        t.pop("description_main", None)
    out.write_text(json.dumps(got))
    assert grade(exp, out, cfg)["perfect"]
