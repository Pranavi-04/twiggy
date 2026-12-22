"""Summaries, the Markdown table and the result files."""

import json
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any

from evals.checker import VIOLATION_TYPES

INR_PER_USD = 86.0  # fixed rate, so reports are comparable over time


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = (len(s) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_run: dict[int, list[bool]] = defaultdict(list)
    for r in rows:
        by_run[r["run"]].append(r["success"])
    rates = [sum(v) / len(v) for v in by_run.values() if v]
    violations = dict.fromkeys(VIOLATION_TYPES, 0)
    for r in rows:
        for k, n in r["violations"].items():
            violations[k] = violations.get(k, 0) + n
    latencies = [r["latency_s"] for r in rows]
    cost = sum(r["cost_usd"] for r in rows)
    return {
        "cases": len({r["case_id"] for r in rows}),
        "conversations": len(rows),
        "runs": len(by_run),
        "success_rate_mean": statistics.mean(rates) if rates else 0.0,
        "success_rate_min": min(rates, default=0.0),
        "success_rate_max": max(rates, default=0.0),
        "violations": violations,
        "violations_total": sum(violations.values()),
        "avg_tool_calls": statistics.mean([r["tool_calls"] for r in rows]) if rows else 0.0,
        "latency_p50_s": percentile(latencies, 0.5),
        "latency_p95_s": percentile(latencies, 0.95),
        "prompt_tokens": sum(r["prompt_tokens"] for r in rows),
        "completion_tokens": sum(r["completion_tokens"] for r in rows),
        "cost_usd": cost,
        "cost_inr": cost * INR_PER_USD,
        "sim_user_cost_usd": sum(r["sim_user_cost_usd"] for r in rows),
        "timed_out": sum(r["timed_out"] for r in rows),
        # infrastructure failures (model unreachable, HTTP errors): counted as failures above
        "errored": sum(r.get("errored", False) for r in rows),
        "retried_after_outage": sum(r.get("attempts", 1) > 1 for r in rows),
        "models_used": sorted({m for r in rows for m in r["models"]}),
    }


def summary_line(client: str, s: dict[str, Any], model: str, date: str) -> str:
    spread = (
        f" (min {s['success_rate_min']:.0%}, max {s['success_rate_max']:.0%} over {s['runs']} runs)"
        if s["runs"] > 1
        else ""
    )
    return (
        f"**{client}**: success {s['success_rate_mean']:.0%}{spread} on {s['cases']} cases, "
        f"violations {s['violations_total']}, infra errors {s['errored']}, "
        f"avg tool calls {s['avg_tool_calls']:.1f}, "
        f"latency p50 {s['latency_p50_s']:.1f} s / p95 {s['latency_p95_s']:.1f} s, "
        f"cost ${s['cost_usd']:.4f} (₹{s['cost_inr']:.2f}), model {model}, {date}"
    )


def table(rows: list[dict[str, Any]]) -> str:
    cases: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        cases[r["case_id"]].append(r)
    out = [
        "| Case | Expected | Actual (last run) | Success | Violations | Tool calls | Latency s "
        "| Cost $ |",
        "|---|---|---|---|---|---|---|---|",
    ]

    def order(case: str) -> tuple[int, str]:
        tail = case.split("-", 1)[-1]
        return (int(tail), "") if tail.isdigit() else (10_000, tail)

    for case in sorted(cases, key=order):
        rs = cases[case]
        ok = sum(r["success"] for r in rs)
        v = sum(sum(r["violations"].values()) for r in rs)
        last = rs[-1]
        actual = (
            last["actual"]
            if last["success"]
            else f"{last['actual']} — {'; '.join(last['reasons'])}"
        )
        out.append(
            f"| {case} | {last['expected']} | {actual.replace('|', '/')} | {ok}/{len(rs)} | {v} "
            f"| {statistics.mean(r['tool_calls'] for r in rs):.1f} "
            f"| {statistics.mean(r['latency_s'] for r in rs):.1f} "
            f"| {statistics.mean(r['cost_usd'] for r in rs):.4f} |"
        )
    return "\n".join(out)


def write(
    out_dir: Path,
    stem: str,
    settings: dict[str, Any],
    rows: list[dict[str, Any]],
    transcripts: list[dict[str, Any]],
    summary: dict[str, Any],
    line: str,
) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    failed = [
        {
            "case_id": r["case_id"],
            "run": r["run"],
            "reasons": r["reasons"],
            "details": r["details"],
            "trace": f"{stem}.jsonl#{r['case_id']}/run{r['run']}",
        }
        for r in rows
        if not r["success"]
    ]
    result = {"settings": settings, "summary": summary, "failed": failed, "rows": rows}
    json_path = out_dir / f"{stem}.json"
    json_path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    jsonl_path = out_dir / f"{stem}.jsonl"
    with jsonl_path.open("w", encoding="utf-8") as f:
        for t in transcripts:
            f.write(json.dumps(t, ensure_ascii=False) + "\n")
    md_path = out_dir / f"{stem}.md"
    md_path.write_text(f"{line}\n\n{table(rows)}\n", encoding="utf-8")
    return [json_path, jsonl_path, md_path]
