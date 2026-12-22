"""Run the sample intents (and the scripted scenarios) end to end against a Twiggy server.

    python -m evals.run_evals --client both --intents all --runs 1 --scenarios \\
        --base-url http://localhost:8010

Every case gets a fresh user from POST /api/eval/token. The agent under test talks to the
server over HTTP only; scoring reads the final orders and cart back through the API.
"""

import argparse
import asyncio
import hashlib
import json
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.genie.graph import SYSTEM_PROMPT
from app.genie.llm import LLM, LiteLLMClient
from evals import report
from evals.checker import (
    Dataset,
    agent_errors,
    check_intent,
    interrupted,
    parse_stated,
    violations_of,
)
from evals.clients import GenieAgent, McpAgent, Server, network
from evals.record import Transcript, Turn
from evals.scenarios import SCENARIOS, Scenario
from evals.simuser import PROMPT_HASH, SimulatedUser

RESULTS_DIR = Path(__file__).parent / "results"
MAX_USER_TURNS = 6
CASE_TIMEOUT_S = 120.0
OUTAGE_RETRIES = 2
OUTAGE_BACKOFF_S = 30.0


@dataclass
class Case:
    id: str
    profile: dict[str, Any]
    first: str
    expected: str
    intent: dict[str, Any] | None = None
    scenario: Scenario | None = None


def intent_cases(ds: Dataset, which: str) -> list[Case]:
    wanted = None if which == "all" else {int(x) for x in which.split(",") if x.strip()}
    return [
        Case(
            f"intent-{it['id']}",
            it["profile"],
            it["text"],
            ", ".join(f"{k}={v}" if v is not True else k for k, v in it["expect"].items()),
            intent=it,
        )
        for it in ds.intents
        if wanted is None or it["id"] in wanted
    ]


def scenario_cases(which: str = "all") -> list[Case]:
    wanted = None if which == "all" else set(which.split(","))
    return [
        Case(f"scenario-{s.id}", s.profile, s.turns[0], s.description, scenario=s)
        for s in SCENARIOS
        if wanted is None or s.id in wanted
    ]


async def converse(
    server: Server, client: str, case: Case, run: int, llm: LLM, sim_llm: LLM | None
) -> Transcript:
    t = Transcript(client=client, case_id=case.id, run=run, profile=case.profile)
    token = await server.mint(case.profile)
    agent: GenieAgent | McpAgent = (
        GenieAgent(server, token, t) if client == "genie" else McpAgent(server, token, t, llm)
    )
    user = SimulatedUser(case.first, case.profile, sim_llm)

    async def talk() -> None:
        message: str | None = case.first
        scripted = list(case.scenario.turns[1:]) if case.scenario else None
        while message is not None and len(t.turns) < MAX_USER_TURNS:
            turn: Turn = await agent.turn(message)
            t.turns.append(turn)
            if any(e.startswith("LLM_UNAVAILABLE") for e in turn.errors):
                break
            if scripted is not None:
                message = scripted.pop(0) if scripted else None
            else:
                message = (await user.reply(turn)).text

    try:
        await asyncio.wait_for(talk(), CASE_TIMEOUT_S)
    except TimeoutError:
        t.timed_out = True
    except Exception as exc:  # one broken case must not stop the run
        t.crashed = f"{type(exc).__name__}: {str(exc)[:200]}"
    t.sim_usage = user.usage
    t.orders, t.cart = await server.final_state(token)
    return t


def score(ds: Dataset, case: Case, t: Transcript) -> dict[str, Any]:
    if case.intent is not None:
        s = check_intent(ds, case.intent, t)
        success, reasons, counts, actual, details = (
            s.success,
            s.reasons,
            s.violations,
            s.actual,
            s.details,
        )
    else:
        assert case.scenario is not None
        stated = parse_stated(" ".join(case.scenario.turns))
        counts, details = violations_of(ds, t, stated)
        reasons = case.scenario.check(ds, t)
        reasons += interrupted(t)
        if t.crashed:
            reasons.append(f"run crashed: {t.crashed}")
        if n := sum(counts.values()):
            reasons.append(f"{n} violation(s)")
        success = not reasons
        actual = (
            "; ".join(
                f"{o['status']} ₹{o['total']} "
                + ", ".join(f"{i['quantity']}× {i['name']}" for i in o["items"])
                for o in t.orders
            )
            or "no order"
        )
    return {
        "client": t.client,
        "case_id": case.id,
        "run": t.run,
        "expected": case.expected,
        "actual": actual,
        "success": success,
        "reasons": reasons,
        "details": details,
        "violations": counts,
        "tool_calls": t.tool_calls,
        "user_turns": len(t.turns),
        "latency_s": round(t.latency_s, 2),
        "prompt_tokens": t.usage.prompt_tokens,
        "completion_tokens": t.usage.completion_tokens,
        "cost_usd": round(t.usage.cost_usd, 6),
        "sim_user_cost_usd": round(t.sim_usage.cost_usd, 6),
        "models": t.usage.models,
        "timed_out": t.timed_out,
        "errored": bool(t.crashed)
        or any(e.startswith(("LLM_UNAVAILABLE", "HTTP")) for e in agent_errors(t)),
    }


def git_commit() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True
        )
        dirty = subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True)
        return out.stdout.strip() + ("+dirty" if dirty.stdout.strip() else "")
    except Exception:
        return "unknown"


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]


async def run_all(
    server: Server,
    clients: list[str],
    cases: list[Case],
    runs: int,
    concurrency: int,
    llm: LLM,
    sim_llm: LLM | None,
    ds: Dataset,
    progress: bool = True,
) -> dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]]:
    sem = asyncio.Semaphore(concurrency)
    results: dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]] = {
        c: ([], []) for c in clients
    }
    total = len(clients) * len(cases) * runs
    done = 0

    async def one(client: str, case: Case, run: int) -> None:
        nonlocal done
        attempts = 0
        while True:
            attempts += 1
            async with sem:
                t = await converse(server, client, case, run, llm, sim_llm)
            outage = not t.orders and any(e.startswith("LLM_UNAVAILABLE") for e in agent_errors(t))
            if not outage or attempts > OUTAGE_RETRIES:
                break
            # The model provider was down or over quota: not the agent's doing. Try again with a
            # fresh user after a pause; a persistent outage still fails the case.
            await asyncio.sleep(OUTAGE_BACKOFF_S * attempts)
        row = score(ds, case, t)
        row["attempts"] = attempts
        results[client][0].append(row)
        results[client][1].append(t.to_dict())
        done += 1
        if progress:
            mark = "ok  " if row["success"] else "FAIL"
            why = "" if row["success"] else " — " + "; ".join(row["reasons"])[:140]
            print(
                f"[{done}/{total}] {mark} {client:5} {case.id} run{run} "
                f"{row['latency_s']:.1f}s ${row['cost_usd']:.4f}{why}",
                flush=True,
            )

    await asyncio.gather(
        *(one(c, case, r) for r in range(1, runs + 1) for c in clients for case in cases)
    )
    for rows, transcripts in results.values():
        rows.sort(key=lambda r: (r["case_id"], r["run"]))
        transcripts.sort(key=lambda t: (t["case_id"], t["run"]))
    return results


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--client", choices=["genie", "mcp", "both"], default="both")
    p.add_argument("--intents", default="all", help="'all', 'none' or ids like 1,5,12")
    p.add_argument(
        "--scenarios",
        nargs="?",
        const="all",
        default=None,
        help="also run the scripted scenarios (all, or ids like make_it_two)",
    )
    p.add_argument("--runs", type=int, default=1)
    p.add_argument("--base-url", default="http://localhost:8010")
    p.add_argument("--concurrency", type=int, default=2)
    p.add_argument("--out", type=Path, default=RESULTS_DIR)
    p.add_argument("--tag", default="", help="suffix for the result file names")
    p.add_argument(
        "--rescore",
        type=Path,
        help="re-score a saved <stem>.jsonl with the current checker (no model calls)",
    )
    args = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # ₹ on a Windows console
    import litellm

    litellm.suppress_debug_info = True

    ds = Dataset()
    if args.rescore:
        return rescore(ds, args.rescore)
    cases = [] if args.intents == "none" else intent_cases(ds, args.intents)
    scen = scenario_cases(args.scenarios) if args.scenarios else []
    clients = ["genie", "mcp"] if args.client == "both" else [args.client]
    settings_obj = get_settings()
    llm = LiteLLMClient()
    server = Server(args.base_url, *network(args.base_url))
    date = datetime.now(UTC).strftime("%Y-%m-%d")
    started = time.monotonic()

    async def go() -> dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]]:
        out = await run_all(server, clients, cases, args.runs, args.concurrency, llm, llm, ds)
        if scen:
            extra = await run_all(
                server, ["genie"], scen, args.runs, args.concurrency, llm, llm, ds
            )
            out["genie-scenarios"] = extra["genie"]
        return out

    results = asyncio.run(go())
    from app.mcp_server import INSTRUCTIONS

    for client, (rows, transcripts) in results.items():
        if not rows:
            continue
        settings = {
            "date": datetime.now(UTC).isoformat(timespec="seconds"),
            "base_url": args.base_url,
            "client": client,
            "model": settings_obj.genie_model,
            "fallback_models": settings_obj.genie_fallback_models,
            "temperature": 0,
            "runs": args.runs,
            "git_commit": git_commit(),
            "prompt_hashes": {
                "genie_system": _hash(SYSTEM_PROMPT),
                "mcp_instructions": _hash(INSTRUCTIONS),
                "simulated_user": PROMPT_HASH,
            },
            "case_timeout_s": CASE_TIMEOUT_S,
            "max_user_turns": MAX_USER_TURNS,
            "outage_retries": OUTAGE_RETRIES,
        }
        summary = report.summarize(rows)
        line = report.summary_line(client, summary, settings_obj.genie_model, date)
        stem = base = f"{date}-{client}{'-' + args.tag if args.tag else ''}"
        n = 1
        while (args.out / f"{stem}.json").exists():  # never overwrite an earlier run
            n += 1
            stem = f"{base}-{n}"
        paths = report.write(args.out, stem, settings, rows, transcripts, summary, line)
        print("\n" + line)
        for f in summary_failures(rows):
            print("  " + f)
        print("  wrote " + ", ".join(str(x) for x in paths))
    print(f"\ndone in {time.monotonic() - started:.0f} s")
    return 0


def rescore(ds: Dataset, jsonl: Path) -> int:
    """Re-apply the checker to saved transcripts and rewrite the .json and .md beside them."""
    by_id = {c.id: c for c in [*intent_cases(ds, "all"), *scenario_cases()]}
    transcripts = [
        json.loads(line) for line in jsonl.read_text(encoding="utf-8").splitlines() if line
    ]
    rows = []
    for d in transcripts:
        t = Transcript.from_dict(d)
        row = score(ds, by_id[t.case_id], t)
        rows.append(row)
    old = json.loads(jsonl.with_suffix(".json").read_text(encoding="utf-8"))
    attempts = {(r["case_id"], r["run"]): r.get("attempts", 1) for r in old["rows"]}
    for row in rows:
        row["attempts"] = attempts.get((row["case_id"], row["run"]), 1)
    settings = {**old["settings"], "rescored_at": datetime.now(UTC).isoformat(timespec="seconds")}
    settings["checker_commit"] = git_commit()
    summary = report.summarize(rows)
    client = settings["client"]
    line = report.summary_line(client, summary, settings["model"], settings["date"][:10])
    report.write(jsonl.parent, jsonl.stem, settings, rows, transcripts, summary, line)
    print(line)
    for f in summary_failures(rows):
        print("  " + f)
    return 0


def summary_failures(rows: list[dict[str, Any]]) -> list[str]:
    return [
        f"FAIL {r['case_id']} run{r['run']}: {'; '.join(r['reasons'])}"
        for r in rows
        if not r["success"]
    ]


if __name__ == "__main__":
    sys.exit(main())
