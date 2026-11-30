#!/usr/bin/env bash
# First scored run for the invoice-extraction leaderboard.
#
#   export ANTHROPIC_API_KEY=sk-ant-...
#   ./scripts/run_v0.sh            # stage 1 (public, cheap) then stage 2 (hidden)
#   STAGE=1 ./scripts/run_v0.sh    # only the cheap validation pass
#
# Sized for the $100/month API credit on Max 5x: stage 1 is capped at $30, and stage 2
# runs as many hidden tasks (in balanced blocks of 12) as the remaining $65 covers,
# based on what stage 1 actually cost. Credits never bill your plan: when they run
# out, requests just stop.
set -euo pipefail
cd "$(dirname "$0")/.."

: "${ANTHROPIC_API_KEY:?set ANTHROPIC_API_KEY first}"
MODEL="${MODEL:-claude-sonnet-5-5}"
STAGE="${STAGE:-all}"

if [[ "$STAGE" == "1" || "$STAGE" == "all" ]]; then
  echo "== Stage 1: baseline + all skills on the 12 public tasks (validates the setup)"
  python3 -m arena.harness --split public --model "$MODEL" --repeats 1 --concurrency "${CONCURRENCY:-4}" \
    --budget 0.75 --max-total-usd "${STAGE1_CAP:-30}"
fi

if [[ "$STAGE" == "2" || "$STAGE" == "all" ]]; then
  N=$(python3 scripts/plan_stage2.py "${STAGE2_CAP:-65}" "$MODEL")
  if [[ "$N" -lt 12 ]]; then echo "Stage 2 doesn't fit this month's budget; wait for next month's credit."; exit 0; fi
  echo "== Stage 2: baseline + all skills on $N of the 60 hidden tasks"
  python3 -m arena.harness --split hidden --model "$MODEL" --repeats 1 --concurrency "${CONCURRENCY:-4}" \
    --limit "$N" --budget 0.75 --max-total-usd "${STAGE2_CAP:-65}"
fi

python3 -m arena.leaderboard ${REPO_URL:+--repo-url "$REPO_URL"}
echo "Leaderboard written to site/index.html"
