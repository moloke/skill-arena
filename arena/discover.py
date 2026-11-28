"""Build the skill registry for a category: pin commits, fetch, scan.

Candidates are curated by hand from public directories (skills.sh, claudemarketplaces,
claudeskills.info, GitHub search). Run:  python -m arena.discover
"""
from __future__ import annotations

import json
import re

from arena.skills import ROOT, head_commit, materialise, scan

# (id, repo, path, display name, runnable, note)
CANDIDATES = {
    "invoice-extraction": [
        ("jessmatth-invoice-auditor", "Jessmatth/invoice-auditor", ".", "invoice-auditor", True, ""),
        ("viprasol-invoice-extractor", "Viprasol-Tech/invoice-extractor", ".", "invoice-extractor", True, ""),
        ("anthropic-pdf", "anthropics/skills", "skills/pdf", "pdf (Anthropic)", True, "General PDF skill, official"),
        ("office-data-extractor", "claude-office-skills/skills", "data-extractor", "data-extractor", True, ""),
        ("office-invoice-organizer", "claude-office-skills/skills", "invoice-organizer", "invoice-organizer", True, ""),
        ("office-smart-ocr", "claude-office-skills/skills", "smart-ocr", "smart-ocr", True, "General OCR"),
        ("composio-invoice-organizer", "ComposioHQ/awesome-claude-skills", "invoice-organizer", "invoice-organizer", True, ""),
        ("sarfraz-invoice-organizer", "sarfraznawaz2005/agent-skills-collection", "invoice-organizer", "invoice-organizer", True, ""),
        ("davila7-invoice-organizer", "davila7/claude-code-templates", "cli-tool/components/skills/productivity/invoice-organizer", "invoice-organizer", True, ""),
        ("microck-invoice-organizer", "microck/ordinary-claude-skills", "skills_all/invoice-organizer", "invoice-organizer", True, ""),
        ("gemini-pdf-parsing", "google-gemini/gemini-managed-agents-templates", "document-processor/skills/pdf-parsing", "pdf-parsing", True, ""),
        ("bicara-invoice-extract-id", "manairalabs/bicara-skills", "skills/invoice-extract-id", "invoice-extract-id", True, "Tuned for Indonesian invoices"),
        ("shinkoku-reading-invoice", "kazukinagata/shinkoku", "skills/reading-invoice", "reading-invoice", True, "Tuned for Japanese tax filing"),
        ("dkyaz-ocr-document-processor", "dkyazzentwatwa/chatgpt-skills", "ocr-document-processor", "ocr-document-processor", True, ""),
        ("aiskillstore-receipt-scanner-master", "aiskillstore/marketplace", "skills/egadams/receipt-scanner-master", "receipt-scanner-master", True, ""),
        ("office-pdf-extraction", "claude-office-skills/skills", "pdf-extraction", "pdf-extraction", True, ""),
        ("office-pdf-ocr", "claude-office-skills/skills", "pdf-ocr", "pdf-ocr", True, ""),
        ("davila7-pdf-processing-pro", "davila7/claude-code-templates", "cli-tool/components/skills/document-processing/pdf-processing-pro", "pdf-processing-pro", True, ""),
        ("expensesnap", "aiskillstore/marketplace", "skills/falconprojectai-arch/expensesnap", "expensesnap", True, ""),
        ("letta-pdf", "letta-ai/skills", "tools/pdf", "pdf (Letta)", True, ""),
        ("paddle-ocr", "mr-shaper/opencode-skills-paddle-ocr", ".", "ocr (PaddleOCR)", True, ""),
        ("iterationlayer-extract-invoice-data", "iterationlayer/skills", "skills/extract-invoice-data", "extract-invoice-data", False, "Needs Iteration Layer API key"),
        ("deepread-invoice", "deepread-tech/skills", "skills/invoice", "invoice (DeepRead)", False, "Needs DeepRead API key"),
        ("laiye-adp-invoice", "Laiye-ADP/adp-skills", "adp-global-invoice-extraction-free", "adp-global-invoice-extraction", False, "Needs Laiye ADP account"),
    ],
}


def build(category: str):
    out = []
    for sid, repo, path, name, runnable, note in CANDIDATES[category]:
        try:
            commit = head_commit(repo)
            entry = {"id": sid, "name": name, "repo": repo, "path": path, "commit": commit,
                     "source_url": f"https://github.com/{repo}/tree/{commit[:12]}/{'' if path == '.' else path}".rstrip("/"),
                     "runnable": runnable, "notes": note}
            d = materialise(entry)
            s = scan(d)
            entry["skill_name"] = re.sub(r"[^a-z0-9-]", "-", (s["frontmatter_name"] or d.name.split("@")[0]).lower())
            entry["install"] = (f"npx skills add {repo} --skill {entry['skill_name']} --agent claude-code"
                                if path != "." else f"git clone https://github.com/{repo} .claude/skills/{entry['skill_name']}")
            entry["scan"] = s
            out.append(entry)
            print(f"{sid:<40} {commit[:8]}  risk={s['risk']:<6} words={s['skill_md_words']:<5} issues={s['structure_issues']}")
        except Exception as e:  # noqa: BLE001
            print(f"{sid:<40} FAILED: {str(e)[:160]}")
    p = ROOT / "skills" / f"{category}.json"
    p.parent.mkdir(exist_ok=True)
    p.write_text(json.dumps(out, indent=2))
    print(f"wrote {len(out)} entries to {p}")


if __name__ == "__main__":
    import sys
    build(sys.argv[1] if len(sys.argv) > 1 else "invoice-extraction")
