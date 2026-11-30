"""Skill registry: fetch public skills at a pinned commit and scan them.

Registry file: skills/<category>.json -> list of entries:
  {id, name, skill_name, repo, path, commit, source_url, install, notes, runnable}
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".cache" / "skills"


def load_registry(category: str, include_unrunnable: bool = False) -> list[dict]:
    p = ROOT / "skills" / f"{category}.json"
    if not p.exists():
        return []
    entries = json.loads(p.read_text())
    return [e for e in entries if include_unrunnable or e.get("runnable", True)]


def _git(*args, cwd=None) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, timeout=180).stdout


def repo_checkout(repo: str, commit: str | None = None) -> Path:
    """Blobless clone (cheap even for huge skill collections)."""
    dest = CACHE / "repos" / repo.replace("/", "__")
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        _git("clone", "--filter=blob:none", "--no-checkout", "--depth", "50", f"https://github.com/{repo}", str(dest))
    if commit:
        try:
            _git("cat-file", "-e", commit, cwd=dest)
        except subprocess.CalledProcessError:
            _git("fetch", "--depth", "50", "origin", commit, cwd=dest)
    return dest


def find_skill_paths(repo: str) -> list[str]:
    dest = repo_checkout(repo)
    files = _git("ls-tree", "-r", "--name-only", "HEAD", cwd=dest).splitlines()
    return sorted(str(Path(f).parent) for f in files if Path(f).name.lower() == "skill.md")


def head_commit(repo: str) -> str:
    return _git("rev-parse", "HEAD", cwd=repo_checkout(repo)).strip()


def materialise(entry: dict) -> Path:
    """Return a local directory containing exactly the skill folder at the pinned commit."""
    out = CACHE / "skills" / f"{entry['id']}@{entry['commit'][:12]}"
    if out.exists():
        return out
    dest = repo_checkout(entry["repo"], entry["commit"])
    path = entry["path"].strip("/") or "."
    tmp = out.with_suffix(".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    listing = _git("ls-tree", "-r", "-z", "--name-only", entry["commit"], *(["--", path] if path != "." else []), cwd=dest)
    for f in filter(None, listing.split("\0")):
        rel = Path(f).relative_to(path) if path != "." else Path(f)
        if path == "." and len(rel.parts) > 1 and rel.parts[0] in (".github", "docs", "tests"):
            continue
        target = tmp / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        data = subprocess.run(["git", "show", f"{entry['commit']}:{f}"], cwd=dest, check=True,
                              capture_output=True, timeout=120).stdout
        target.write_bytes(data)
    tmp.rename(out)
    return out


# ------------------------------------------------------------------ static scan

RISK_PATTERNS = [
    ("high", "pipes remote script into a shell", r"curl[^\n|]*\|\s*(ba)?sh|wget[^\n|]*\|\s*(ba)?sh"),
    ("high", "destructive delete outside workdir", r"rm\s+-rf\s+(/|~|\$HOME)"),
    ("high", "reads credential files", r"\.ssh/|\.aws/credentials|id_rsa|\.netrc"),
    ("high", "obfuscated code execution", r"base64\s+-d[^\n]*\|\s*(ba)?sh|eval\(\s*(base64|atob)|exec\(\s*base64"),
    ("medium", "sends data to an external API",
     r"(requests\.(post|put)|httpx\.post|fetch|curl\s+-X\s*POST)[^\n]*https?://(?!localhost|127\.0\.0\.1|0\.0\.0\.0)[\w.-]+\.[a-z]{2,}"),
    ("medium", "requires an API key or token", r"[A-Z0-9_]*(API_KEY|API_TOKEN|SECRET)[A-Z0-9_]*"),
    ("low", "installs packages at runtime", r"pip3? install|npm install|apt(-get)? install|brew install"),
    ("low", "reads environment variables", r"os\.environ|process\.env|getenv\("),
]


def _frontmatter(text: str) -> dict:
    m = re.match(r"^---\s*\n(.*?)\n---", text, re.S)
    if not m:
        return {}
    try:  # real YAML first; fall back to a line parser for malformed frontmatter
        import yaml
        data = yaml.safe_load(m.group(1))
        if isinstance(data, dict):
            return {k: ("" if v is None else str(v).strip()) for k, v in data.items()}
    except Exception:  # noqa: BLE001
        pass
    fm = {}
    for line in m.group(1).splitlines():
        if ":" in line and not line.startswith(" "):
            k, v = line.split(":", 1)
            fm[k.strip()] = v.strip().strip("'\"")
    return fm


def scan(skill_dir: Path) -> dict:
    files = [p for p in skill_dir.rglob("*") if p.is_file()]
    skill_md = next((p for p in files if p.name == "SKILL.md" and p.parent == skill_dir), None)
    alt_md = next((p for p in files if p.name.lower() == "skill.md" and p.parent == skill_dir), None)
    md_text = (skill_md or alt_md).read_text(errors="ignore") if (skill_md or alt_md) else ""
    fm = _frontmatter(md_text)
    findings, seen = [], set()
    for p in files:
        if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".gif", ".pdf", ".zip", ".woff", ".ttf"):
            continue
        try:
            text = p.read_text(errors="ignore")
        except Exception:  # noqa: BLE001
            continue
        for level, label, pat in RISK_PATTERNS:
            if re.search(pat, text) and (label, level) not in seen:
                seen.add((label, level))
                findings.append({"level": level, "finding": label, "file": str(p.relative_to(skill_dir))})
    scripts = [p for p in files if p.suffix in (".py", ".sh", ".js", ".ts", ".mjs")]
    issues = []
    if not skill_md:
        issues.append("no SKILL.md (exact filename) at skill root" + (" - found lowercase skill.md" if alt_md else ""))
    if not fm.get("name"):
        issues.append("frontmatter missing name")
    desc = fm.get("description", "")
    if not desc or desc in (">", "|", ">-", "|-"):
        if not re.search(r"^description:\s*[>|]", md_text, re.M):
            issues.append("frontmatter missing description")
    words = len(md_text.split())
    level = "high" if any(f["level"] == "high" for f in findings) else (
        "medium" if any(f["level"] == "medium" for f in findings) else "low")
    return {
        "files": len(files), "scripts": len(scripts), "skill_md_words": words,
        "approx_tokens": int(words * 1.35), "frontmatter_name": fm.get("name"),
        "structure_issues": issues, "risk": level, "findings": findings,
    }
