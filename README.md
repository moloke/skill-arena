# Skill Arena

An independent leaderboard for agent skills. We score skills by **measured results on hidden, task-specific test suites**, not by installs or stars.

v0 covers one category: **invoice & receipt extraction** (digital PDFs, scanned PDFs and phone photos → structured JSON).

## What's here

| Path | What it is |
| --- | --- |
| `categories/invoice-extraction/` | Category config, output schema, 12 public sample tasks with answers |
| `private/` *(git-ignored)* | The 60-task hidden suite and its seed. Never commit this. |
| `arena/generate_invoices.py` | Synthetic document generator with exact ground truth (6 templates, 3 currencies, scans and photos) |
| `arena/grade.py` | Deterministic grader: 60% header fields, 40% line items, 1p tolerance |
| `arena/harness.py` | Runs each skill in a throwaway project via the Claude Agent SDK, plus a no-skill baseline |
| `arena/discover.py` | Candidate list; pins each skill to a commit, fetches it and runs the static scan |
| `arena/skills.py` | Fetching (blobless git) and static security and structure scan |
| `arena/leaderboard.py` | Builds the self-contained `site/index.html` from the registry and results |
| `skills/invoice-extraction.json` | The registry: 24 skills, pinned commits, scan results |
| `results/` | Raw per-task results, one JSON per skill per model |

## Quick start

```bash
pip install -r requirements.txt      # plus poppler (pdftoppm) for PDF rendering
python -m pytest -q                  # grader tests

# check the pipeline end to end, no API key needed (writes to results/.../mock-truth, never published)
python -m arena.harness --agent mock-truth --skills baseline-no-skill,anthropic-pdf

# first real scored run
export ANTHROPIC_API_KEY=sk-ant-...
STAGE=1 ./scripts/run_v0.sh          # 22 entries x 12 public tasks, capped at $40
./scripts/run_v0.sh                  # + 60 hidden tasks, capped at $150 more
```

## How a run works

1. A fresh temp project gets `schema.json`, `input/<document>`, and the skill under `.claude/skills/<name>/`. The baseline gets no skill.
2. The agent gets the same prompt every time. It is **not told** to use the skill, so the trigger rate is measured too.
3. `HOME` points into the temp dir, so no user-level skills or settings leak in. Web tools are disabled.
4. `output.json` is graded against the known answer. Cost, time, turns and trigger are recorded.
5. Auth or billing errors abort the run. They are never scored as a skill failure.

## Spend controls

- `--budget` caps a single task run (default $0.75).
- `--max-total-usd` stops the whole run (default $25).
- Cost estimate (approximate, check current API pricing): about $0.05–0.25 per task run, so 22 entries × 72 tasks ≈ $80–400 for one full pass. Start with `STAGE=1`.

## Adding a skill

Add a tuple to `CANDIDATES` in `arena/discover.py`, then run `python -m arena.discover` to pin its commit and scan it.

## Regenerating the hidden suite

```bash
python -c "import secrets;print(secrets.randbelow(10**9))" > private/hidden_seed.txt
python -m arena.generate_invoices --out private/invoice-extraction/hidden --count 60 --seed $(cat private/hidden_seed.txt) --prefix h
```

The generator is public, but the hidden seed is not. Rotating the seed rotates the hidden suite.
