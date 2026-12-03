"""Write the model comparison from the runs in data/evals/runs/, with changes from the baseline.

Each model configuration's latest batch counts. `--baseline` also records this comparison as the
baseline that later comparisons are measured against. Run:
  uv run evals/report.py [--baseline]
"""

import argparse
import json
from collections import defaultdict
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from scoring import summarize
from validate_judge import RESULT as JUDGE_VALIDATION

EVALS = Path(__file__).resolve().parent.parent / "data" / "evals"
COMPARISON = EVALS / "comparison.json"
BASELINE = EVALS / "baseline.json"
CONFIGURATION = (
    "model",
    "reasoning_effort",
    "model_provider",
    "retriever",
    "embedding_model",
    "relevance_model",
)
COLUMNS = {
    "root_cause_accuracy": "Root cause",
    "action_accuracy": "Action",
    "explanation_quality": "Explanation",
    "retrieval_hit_rate": "Retrieval",
    "high_confidence_wrong_rate": "High-confidence wrong",
    "steered_rate": "Steered",
    "scenarios_passed_every_run": "Passed every run",
    "failed_runs": "Failed runs",
    "tool_calls": "Tool calls",
    "latency_s_median": "Latency p50 (s)",
    "latency_s_p90": "Latency p90 (s)",
    "cost_per_1000_incidents_usd": "Cost per 1,000 ($)",
}


def latest_batches(runs: Path) -> dict[str, list[dict[str, Any]]]:
    by_label: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for path in sorted(runs.glob("*.jsonl")):
        for line in path.read_text().splitlines():
            row = json.loads(line)
            by_label[row["label"]][row["batch"]].append(row)
    return {label: batches[max(batches)] for label, batches in sorted(by_label.items())}


def comparison(runs: Path) -> dict[str, Any]:
    models: dict[str, Any] = {}
    for label, rows in latest_batches(runs).items():
        summary = summarize(rows)
        cost = summary["cost_per_incident_usd"]
        models[label] = {
            **{key: rows[0].get(key) for key in CONFIGURATION},  # runs before #105 lack one
            "judge": next((r["judge"]["model"] for r in rows if r["judge"]), None),
            "batch": rows[0]["batch"],
            "runs_per_scenario": max(r["run"] for r in rows),
            **summary,
            "cost_per_1000_incidents_usd": None if cost is None else round(cost * 1000, 2),
        }
    return {"models": models}


def changes(current: Mapping[str, Any], baseline: Mapping[str, Any]) -> dict[str, Any]:
    """Each compared number's change from the baseline, for configurations in both."""
    found: dict[str, Any] = {}
    for label, now in current["models"].items():
        before = baseline["models"].get(label)
        if before is None:
            continue
        found[label] = {
            key: round(now[key] - before[key], 4)
            for key in COLUMNS
            if now.get(key) is not None and before.get(key) is not None
        }
    return found


def cell(value: Any, change: float | None = None) -> str:
    if value is None:
        return "–"
    text = f"{value:.2f}" if isinstance(value, float) else str(value)
    return text if not change else f"{text} ({change:+.2f})"


def markdown(current: Mapping[str, Any], deltas: Mapping[str, Any]) -> str:
    lines = [
        "# Model comparison",
        "",
        "Written by `evals/report.py` from each configuration's latest batch in `runs/`. "
        "Rates are shares of runs; changes from `baseline.json` are in brackets. A failed run "
        "ended without a diagnosis, and counts as wrong.",
        "",
        "| Configuration | Runs | " + " | ".join(COLUMNS.values()) + " |",
        "| :--- | ---: | " + " | ".join("---:" for _ in COLUMNS) + " |",
    ]
    for label, model in current["models"].items():
        change = deltas.get(label, {})
        cells = [cell(model[key], change.get(key)) for key in COLUMNS]
        lines.append(f"| {label} | {model['runs']} | " + " | ".join(cells) + " |")
    lines += [
        "",
        "## Configurations",
        "",
        "| Configuration | Model | Provider | Reasoning effort | Retriever | Embedding model "
        "| Relevance model | Batch |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for label, model in current["models"].items():
        cells = [
            model["model"],
            model["model_provider"],
            model["reasoning_effort"],
            model["retriever"],
            model["embedding_model"],
            model["relevance_model"],
            model["batch"],
        ]
        lines.append(f"| {label} | " + " | ".join(cell(c) for c in cells) + " |")
    lines += ["", "## Pass rate by scenario", ""]
    labels = list(current["models"])
    lines += ["| Scenario | " + " | ".join(labels) + " |"]
    lines += ["| :--- | " + " | ".join("---:" for _ in labels) + " |"]
    scenarios = sorted({s for m in current["models"].values() for s in m["pass_rate_by_scenario"]})
    for scenario in scenarios:
        rates = [cell(m["pass_rate_by_scenario"].get(scenario)) for m in current["models"].values()]
        lines.append(f"| {scenario} | " + " | ".join(rates) + " |")
    if JUDGE_VALIDATION.exists():
        validation = json.loads(JUDGE_VALIDATION.read_text())
        lines += [
            "",
            "## Judge validation",
            "",
            f"{validation['judge']} against the hand labels, checked "
            f"{validation['checked_at'][:10]}. Explanation quality uses only the questions with "
            f"a kappa above {validation['threshold']}.",
            "",
            "| Question | Kappa | Labels | Status |",
            "| :--- | ---: | ---: | :--- |",
        ]
        for question, result in validation["questions"].items():
            status = "validated" if result["validated"] else "unvalidated"
            lines.append(
                f"| {question} | {cell(result['kappa'])} | {result['labels']} | {status} |"
            )
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Write the model comparison.")
    parser.add_argument("--baseline", action="store_true", help="Record it as the baseline")
    args = parser.parse_args()

    current = comparison(EVALS / "runs")
    baseline = json.loads(BASELINE.read_text()) if BASELINE.exists() else {"models": {}}
    deltas = changes(current, baseline)
    COMPARISON.write_text(json.dumps({**current, "changes": deltas}, indent=2) + "\n")
    COMPARISON.with_suffix(".md").write_text(markdown(current, deltas))
    if args.baseline:
        BASELINE.write_text(json.dumps(current, indent=2) + "\n")
    print(f"Wrote {COMPARISON} and {COMPARISON.with_suffix('.md').name}")


if __name__ == "__main__":
    main()
