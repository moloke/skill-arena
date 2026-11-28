#!/usr/bin/env bash
# First scored run for the invoice-extraction leaderboard.
#
#   export ANTHROPIC_API_KEY=sk-ant-...
#   ./scripts/run_v0.sh            # stage 1 (public, cheap) then stage 2 (hidden)
#   STAGE=1 ./scripts/run_v0.sh    # only the cheap validation pass
#
# Spend is capped per task (--budget) and per stage (--max-total-usd).
set -euo pipefail
cd "$(dirname "$0")/.."

: "${ANTHROPIC_API_KEY:?set ANTHROPIC_API_KEY first}"
MODEL="${MODEL:-claude-sonnet-5-5}"
STAGE="${STAGE:-all}"

if [[ "$STAGE" == "1" || "$STAGE" == "all" ]]; then
  echo "== Stage 1: baseline + all skills on the 12 public tasks (validates the setup)"
  python3 -m arena.harness --split public --model "$MODEL" --repeats 1 --concurrency 4 \
    --budget 0.75 --max-total-usd "${STAGE1_CAP:-40}"
fi

if [[ "$STAGE" == "2" || "$STAGE" == "all" ]]; then
  echo "== Stage 2: baseline + all skills on the 60 hidden tasks"
  python3 -m arena.harness --split hidden --model "$MODEL" --repeats 1 --concurrency 4 \
    --budget 0.75 --max-total-usd "${STAGE2_CAP:-150}"
fi

python3 -m arena.leaderboard ${REPO_URL:+--repo-url "$REPO_URL"}
echo "Leaderboard written to site/index.html"
