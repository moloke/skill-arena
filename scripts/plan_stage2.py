"""Pick how many hidden tasks fit the remaining monthly budget, from stage-1 costs.

Prints an integer task count (a multiple of 12, so every document type is covered equally).
"""
import json
import statistics
import sys
from pathlib import Path

budget = float(sys.argv[1])            # USD left for stage 2
model = sys.argv[2]
root = Path(__file__).resolve().parents[1] / "results" / "invoice-extraction" / "public" / model
costs, entries = [], 0
for f in root.glob("*.json"):
    s = json.loads(f.read_text())["summary"]
    if s["cost_per_task_usd"] is not None:
        costs.append(s["cost_per_task_usd"])
        entries += 1
if not costs:
    sys.exit("no stage-1 results with costs; run stage 1 first")
per_task_all = statistics.mean(costs) * entries * 1.15   # 15% headroom: hidden docs skew harder
n = 60 if per_task_all == 0 else int(budget // per_task_all) // 12 * 12
print(max(0, min(60, n)))
print(f"stage-1 mean cost/task ${statistics.mean(costs):.3f} x {entries} entries -> {n} hidden tasks fit ${budget:.0f}",
      file=sys.stderr)
