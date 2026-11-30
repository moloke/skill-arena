"""Run skills against a category's tasks and grade the results.

Each (skill, task, repeat) runs in a fresh temp project:

    workdir/
      .claude/skills/<skill>/   <- the skill under test (absent for the baseline)
      schema.json
      input/<document>

The agent gets the category prompt only. It is NOT told to use the skill; whether
it loads the skill on its own is recorded as the trigger rate.

Agents:
  claude       real run via the Claude Agent SDK (needs ANTHROPIC_API_KEY)
  mock-truth   writes the expected answer (pipeline sanity check, never published)
  mock-noisy   writes a corrupted answer (pipeline sanity check, never published)
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import json
import os
import random
import shutil
import statistics
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from arena.grade import grade
from arena.skills import load_registry, materialise

ROOT = Path(__file__).resolve().parents[1]
BASELINE = "baseline-no-skill"


def task_dirs(category: str, split: str) -> list[Path]:
    base = ROOT / ("categories" if split.startswith("public") else "private") / category / split
    if not base.exists():
        raise SystemExit(f"no {split} tasks at {base}")
    return sorted(p for p in base.iterdir() if p.is_dir())


def prepare_workdir(task: Path, cat_dir: Path, skill_dir: Path | None, skill_name: str | None) -> Path:
    runs = Path(os.environ.get("ARENA_WORKDIR", tempfile.gettempdir()))
    runs.mkdir(parents=True, exist_ok=True)
    wd = Path(tempfile.mkdtemp(prefix="arena-", dir=runs))
    shutil.copytree(task / "input", wd / "input")
    shutil.copy(cat_dir / "schema.json", wd / "schema.json")
    if skill_dir:
        shutil.copytree(skill_dir, wd / ".claude" / "skills" / skill_name,
                        ignore=shutil.ignore_patterns(".git"))
    (wd / ".home").mkdir()
    return wd


# ------------------------------------------------------------------ agents

async def run_claude(wd: Path, prompt: str, skill_name: str | None, model: str, budget: float, max_turns: int) -> dict:
    from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ResultMessage, ToolUseBlock, query

    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise SystemExit("ANTHROPIC_API_KEY is not set")
    env = {
        "ANTHROPIC_API_KEY": key,
        "ANTHROPIC_BASE_URL": os.environ.get("ARENA_ANTHROPIC_BASE_URL", "https://api.anthropic.com"),
        "HOME": str(wd / ".home"),           # no user-level skills, settings or memory leak in
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    }
    extra = {}
    if os.environ.get("ARENA_PRIVATE_TMP") == "1":
        # each agent gets its own /tmp, so parallel runs can't read each other's scratch files
        import claude_agent_sdk
        env["ARENA_REAL_CLAUDE"] = str(Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude")
        extra["cli_path"] = str(ROOT / "scripts" / "claude_private_tmp.sh")
    opts = ClaudeAgentOptions(
        **extra,
        cwd=str(wd),
        model=model,
        system_prompt={"type": "preset", "preset": "claude_code"},  # the real Claude Code prompt, as users run it
        max_buffer_size=50 * 1024 * 1024,  # scanned pages come back as large image messages
        setting_sources=["project"],
        skills=[skill_name] if skill_name else [],
        tools={"type": "preset", "preset": "claude_code"},
        disallowed_tools=["WebFetch", "WebSearch", "Task", "Agent"],
        permission_mode="bypassPermissions",
        max_turns=max_turns,
        max_budget_usd=budget,
        env=env,
    )
    triggered, tool_calls, result = False, 0, None
    async for msg in query(prompt=prompt, options=opts):
        if isinstance(msg, AssistantMessage):
            for block in msg.content:
                if isinstance(block, ToolUseBlock):
                    tool_calls += 1
                    if block.name == "Skill" and skill_name and skill_name in json.dumps(block.input):
                        triggered = True
                    # reading SKILL.md directly also counts as using the skill
                    if block.name == "Read" and skill_name and f"skills/{skill_name}/" in json.dumps(block.input):
                        triggered = True
        elif isinstance(msg, ResultMessage):
            result = msg
    return {
        "triggered": triggered if skill_name else None,
        "tool_calls": tool_calls,
        "cost_usd": getattr(result, "total_cost_usd", None),
        "turns": getattr(result, "num_turns", None),
        "agent_error": (result.subtype if result and result.is_error else None),
        "usage": getattr(result, "usage", None),
    }


def run_mock(wd: Path, task: Path, noisy: bool, rng: random.Random, skill_name: str | None) -> dict:
    exp = json.loads((task / "expected.json").read_text())
    out = copy.deepcopy(exp)
    if noisy and "transactions" in out:
        tx = out["transactions"]
        if tx and rng.random() < 0.5:
            tx.pop(rng.randrange(len(tx)))
        if tx and rng.random() < 0.3:
            tx[0]["amount"] = -tx[0]["amount"]
        if rng.random() < 0.2:
            out["account"]["closing_balance"] += 1
    elif noisy:
        if rng.random() < 0.5:
            out["total"] = round(out["total"] * 1.01, 2)
        if rng.random() < 0.4:
            out["issue_date"] = "2026-13-01"
        if out["line_items"] and rng.random() < 0.5:
            out["line_items"].pop()
    (wd / "output.json").write_text(json.dumps(out))
    return {"triggered": True if skill_name else None, "tool_calls": 0, "cost_usd": 0.0, "turns": 0, "agent_error": None, "usage": None}


# ------------------------------------------------------------------ runner

SPENT = {"usd": 0.0}


async def run_one(sem, *, agent, cat, cat_dir, task, skill, skill_dir, repeat, model, budget, max_turns, keep, invoke=False):
    async with sem:
        if SPENT["usd"] >= SPENT.get("cap", float("inf")):
            raise SystemExit(f"total spend cap reached (${SPENT['usd']:.2f}); stopping before more runs")
        meta = json.loads((task / "meta.json").read_text())
        skill_name = None if skill["id"] == BASELINE else skill["skill_name"]
        wd = prepare_workdir(task, cat_dir, skill_dir, skill_name)
        prompt = cat["prompt"].format(input_path=meta["input"])
        if invoke and skill_name:
            # "told to use it" mode: the one sentence a user would add when they pick a skill themselves
            prompt += f" Use the {skill_name} skill for this."
        t0 = time.monotonic()
        info = None
        for attempt in range(2):  # one retry for transient infra errors
            try:
                if agent == "claude":
                    info = await run_claude(wd, prompt, skill_name, model, budget, max_turns)
                else:
                    info = run_mock(wd, task, agent == "mock-noisy",
                                    random.Random(f"{task.name}{skill['id']}{repeat}"), skill_name)
                break
            except SystemExit:
                raise
            except Exception as e:  # noqa: BLE001
                msg = f"{e.__class__.__name__}: {str(e)[:200]}"
                if "Authentication" in msg or "invalid x-api-key" in msg or "credit balance" in msg:
                    # never score a skill for our own infra/billing problems
                    raise SystemExit(f"aborting run: {msg}")
                info = {"triggered": False, "tool_calls": 0, "cost_usd": None, "turns": None,
                        "agent_error": msg, "usage": None}
        secs = round(time.monotonic() - t0, 2)
        SPENT["usd"] += info.get("cost_usd") or 0.0
        g = grade(json.loads((task / "expected.json").read_text()), wd / cat["output_file"], cat)
        if not keep:
            shutil.rmtree(wd, ignore_errors=True)
        rec = {"task": task.name, "difficulty": meta["difficulty"], "variant": meta["variant"],
               "template": meta["template"], "repeat": repeat, "seconds": secs, **info,
               "score": g["score"], "header": g.get("header"), "lines": g.get("lines"),
               "perfect": g.get("perfect", False), "grade_error": g["error"], "fields": g["fields"]}
        print(f"  {skill['id']:<40} {task.name} r{repeat}  score={g['score']:.3f}  {secs:>6}s"
              + (f"  ERR {info['agent_error']}" if info.get("agent_error") else ""), flush=True)
        return rec


def aggregate(records: list[dict], repeats: int, fail_below: float = 0.9) -> dict:
    by_repeat = {}
    for r in records:
        by_repeat.setdefault(r["repeat"], []).append(r["score"])
    repeat_means = [statistics.mean(v) for v in by_repeat.values()]
    costs = [r["cost_usd"] for r in records if r["cost_usd"] is not None]
    trig = [r["triggered"] for r in records if r["triggered"] is not None]
    diff = {}
    for r in records:
        diff.setdefault(r["difficulty"], []).append(r["score"])
    return {
        "score": round(statistics.mean(r["score"] for r in records), 4),
        "score_spread": round(statistics.pstdev(repeat_means), 4) if len(repeat_means) > 1 else 0.0,
        "perfect_rate": round(sum(r["perfect"] for r in records) / len(records), 4),
        # share of runs a user would have to redo: score under the category's bar (or no usable output)
        "fail_rate": round(sum(r["score"] < fail_below for r in records) / len(records), 4),
        "cost_per_task_usd": round(statistics.mean(costs), 4) if costs else None,
        "seconds_per_task": round(statistics.mean(r["seconds"] for r in records), 2),
        "trigger_rate": round(sum(trig) / len(trig), 4) if trig else None,
        "error_rate": round(sum(bool(r["agent_error"] or r["grade_error"]) for r in records) / len(records), 4),
        "by_difficulty": {k: round(statistics.mean(v), 4) for k, v in sorted(diff.items())},
        "tasks": len({r["task"] for r in records}),
        "runs": len(records),
        "repeats": repeats,
    }


async def run(args):
    cat_dir = ROOT / "categories" / args.category
    cat = json.loads((cat_dir / "category.json").read_text())
    tasks = task_dirs(args.category, args.split)[: args.limit or None]
    registry = load_registry(args.category)
    wanted = set(args.skills.split(",")) if args.skills else None
    skills = [{"id": BASELINE, "skill_name": None, "name": "No skill (baseline)"}] + registry
    skills = [s for s in skills if not wanted or s["id"] in wanted]
    sem = asyncio.Semaphore(args.concurrency)
    SPENT["cap"] = args.max_total_usd
    model_slug = (args.model if args.agent == "claude" else args.agent) + ("+invoked" if args.invoke else "")
    out_dir = ROOT / "results" / args.category / args.split / model_slug
    out_dir.mkdir(parents=True, exist_ok=True)
    for skill in skills:
        skill_dir = None
        if skill["id"] != BASELINE:
            try:
                skill_dir = materialise(skill)
            except Exception as e:  # noqa: BLE001
                print(f"skip {skill['id']}: could not fetch ({e})")
                continue
        print(f"== {skill['id']} on {len(tasks)} {args.split} tasks x{args.repeats} [{model_slug}]")
        out_file = out_dir / f"{skill['id']}.json"
        redo = set(args.redo_tasks.split(",")) if args.redo_tasks else set()
        previous = json.loads(out_file.read_text())["records"] if (args.append or redo) and out_file.exists() else []
        if redo:
            previous = [r for r in previous if r["task"] not in redo]
            tasks_now = [t for t in tasks if t.name in redo]
            offset = 0
        else:
            tasks_now = tasks
            offset = 1 + max((r["repeat"] for r in previous), default=-1)
        jobs = [run_one(sem, agent=args.agent, cat=cat, cat_dir=cat_dir, task=t, skill=skill, skill_dir=skill_dir,
                        repeat=offset + r, model=args.model, budget=args.budget, max_turns=args.max_turns, keep=args.keep,
                        invoke=args.invoke)
                for r in range(args.repeats) for t in tasks_now]
        records = previous + list(await asyncio.gather(*jobs))
        result = {
            "skill": {k: v for k, v in skill.items() if k not in ("scan",)},
            "category": args.category, "category_version": cat["version"], "split": args.split,
            "agent": args.agent, "model": args.model if args.agent == "claude" else None,
            "mode": "invoked" if args.invoke else "unprompted",
            "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "summary": aggregate(records, len({r["repeat"] for r in records}), cat["scoring"].get("fail_below", 0.9)),
            "records": records,
        }
        (out_dir / f"{skill['id']}.json").write_text(json.dumps(result, indent=2))
        s = result["summary"]
        print(f"   -> score {s['score']:.3f}  perfect {s['perfect_rate']:.0%}  fail {s['fail_rate']:.0%}  trigger {s['trigger_rate']}  "
              f"cost/task {s['cost_per_task_usd']}  (total spent ${SPENT['usd']:.2f})")


def main():
    ap = argparse.ArgumentParser(description="Run skills against a benchmark category")
    ap.add_argument("--category", default="invoice-extraction")
    ap.add_argument("--split", default="public", help="public, hidden, public-hard, hidden-hard, calib")
    ap.add_argument("--agent", choices=["claude", "mock-truth", "mock-noisy"], default="claude")
    ap.add_argument("--model", default="claude-sonnet-5-5")
    ap.add_argument("--skills", help="comma-separated skill ids (default: all + baseline)")
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--limit", type=int, default=0, help="only the first N tasks")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--budget", type=float, default=0.75, help="max USD per single task run")
    ap.add_argument("--max-turns", type=int, default=40)
    ap.add_argument("--max-total-usd", type=float, default=25.0, help="hard stop for the whole run")
    ap.add_argument("--keep", action="store_true", help="keep temp workdirs for debugging")
    ap.add_argument("--append", action="store_true", help="add repeats to existing results instead of replacing them")
    ap.add_argument("--invoke", action="store_true", help="tell the agent to use the skill (adds one sentence to the prompt)")
    ap.add_argument("--redo-tasks", help="comma-separated task ids to re-run (replacing their records), keeping the rest")
    asyncio.run(run(ap.parse_args()))


if __name__ == "__main__":
    main()
