#!/usr/bin/env bash
# First scored run for the bank-statements category (Haiku, where the probe showed skills matter).
#
#   export ANTHROPIC_API_KEY=sk-ant-...
#   ./scripts/run_statements.sh             # all stages, about $25 in total
#   STAGE=smoke ./scripts/run_statements.sh # 4 public tasks x 3 configs, about $0.50
#
# Stages (each has its own hard cap; the harness stops before going over it):
#   smoke  baseline + 2 skills on 4 public tasks: checks keys, sandbox, grader      cap $1.50
#   main   baseline + every runnable skill on all 48 hidden tasks, Haiku            cap $18
#   repeat baseline twice more on the hidden set, so skills are compared to noise   cap $2.50
#   sonnet baseline on 20 hidden tasks with Sonnet (is a bigger model the fix?)     cap $3
set -euo pipefail
cd "$(dirname "$0")/.."

: "${ANTHROPIC_API_KEY:?set ANTHROPIC_API_KEY first}"
export ARENA_PRIVATE_TMP="${ARENA_PRIVATE_TMP:-1}"          # each agent gets its own /tmp
export ARENA_WORKDIR="${ARENA_WORKDIR:-/home/claude/arena-runs}"
STAGE="${STAGE:-all}"
CAT=bank-statements
HAIKU=claude-haiku-5-5
C="${CONCURRENCY:-6}"
run() { python3 -m arena.harness --category "$CAT" --budget 0.5 --concurrency "$C" "$@"; }

if [[ "$STAGE" == smoke || "$STAGE" == all ]]; then
  echo "== smoke"
  run --split public --model "$HAIKU" --limit 4 --max-total-usd 1.5 \
      --skills baseline-no-skill,letta-pdf,onewave-statement-extract-and-prove
  python3 - <<'EOF'
import json, glob, sys
bad = []
for f in glob.glob("results/bank-statements/public/claude-haiku-5-5/*.json"):
    s = json.load(open(f))["summary"]
    print(f.split("/")[-1], s["score"], s["cost_per_task_usd"], s["error_rate"])
    if s["error_rate"] > 0.25 or s["score"] < 0.3:
        bad.append(f)
if bad:
    sys.exit(f"smoke test looks wrong, stopping before the paid run: {bad}")
EOF
fi

if [[ "$STAGE" == main || "$STAGE" == all ]]; then
  echo "== main: all skills x 48 hidden tasks"
  run --split hidden --model "$HAIKU" --repeats 1 --max-total-usd "${MAIN_CAP:-18}"
fi

if [[ "$STAGE" == repeat || "$STAGE" == all ]]; then
  echo "== repeat: baseline x2 more"
  run --split hidden --model "$HAIKU" --repeats 2 --append --skills baseline-no-skill --max-total-usd "${REPEAT_CAP:-2.5}"
fi

if [[ "$STAGE" == sonnet || "$STAGE" == all ]]; then
  echo "== sonnet baseline on 20 tasks"
  run --split hidden --model claude-sonnet-5-5 --limit 20 --skills baseline-no-skill --max-total-usd "${SONNET_CAP:-3}" --budget 1.0
fi

python3 - <<'EOF'
import json, glob
tot = 0.0
for f in glob.glob("results/bank-statements/*/*/*.json"):
    tot += sum(r.get("cost_usd") or 0 for r in json.load(open(f))["records"])
print(f"bank-statements spend so far: ${tot:.2f}")
EOF
