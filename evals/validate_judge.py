"""Validate the judge against the hand labels: Cohen's kappa for each typed question (#75).

Run: uv run evals/validate_judge.py
It calls jev-1.13 once per labeled explanation and writes data/evals/judge-validation.json.
A question with a kappa of 0.6 or below is unvalidated, and scores leave it out.
"""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from judge import Judge, Judging, Reference, Verdict, cohen_kappa
from labeling import LABELS_FILE, load

RESULT = LABELS_FILE.with_name("judge-validation.json")
QUESTIONS = (
    "same_root_cause",
    "evidence_cited",
    "red_herring_ruled_out",
    "contradicts_reference",
    "confidence_fits",
)
THRESHOLD = 0.6


def reference(scenario: dict[str, Any]) -> Reference:
    return Reference(
        explanation=scenario["reference"],
        evidence=tuple(point["text"] for point in scenario["evidence"]),
        red_herring=scenario["red_herring"],
    )


def pairs(
    scenario: dict[str, Any], labels: dict[str, Any], verdict: Verdict
) -> list[tuple[str, bool | None, bool]]:
    """(question, judge's answer, label) for every label this explanation has. Evidence gives one
    pair per key evidence point; the red herring question only applies where there is one."""
    found: list[tuple[str, bool | None, bool]] = []
    for question in ("same_root_cause", "contradicts_reference", "confidence_fits"):
        found.append((question, verdict.labels[question], labels[question] == "yes"))
    for point in scenario["evidence"]:
        cited = point["n"] in labels["evidence_cited"]
        found.append(("evidence_cited", verdict.labels[f"evidence_{point['n']}"], cited))
    if scenario["red_herring"] is not None:
        answer = verdict.labels["red_herring_ruled_out"]
        found.append(("red_herring_ruled_out", answer, labels["red_herring_ruled_out"] == "yes"))
    return found


def agreement(rows: list[tuple[str, bool | None, bool]]) -> dict[str, dict[str, Any]]:
    report: dict[str, dict[str, Any]] = {}
    for question in QUESTIONS:
        answered = [(a, b) for q, a, b in rows if q == question and a is not None]
        unanswered = sum(1 for q, a, _ in rows if q == question and a is None)
        judge = [a for a, _ in answered]
        labels = [b for _, b in answered]
        kappa = cohen_kappa(judge, labels) if answered else None
        report[question] = {
            "kappa": None if kappa is None else round(kappa, 3),
            "labels": len(answered),
            "unanswered": unanswered,
            "percent_agreement": round(sum(a == b for a, b in answered) / len(answered), 3)
            if answered
            else None,
            "validated": kappa is not None and kappa > THRESHOLD,
        }
    return report


def validate(judge: Judging, labels_file: Path = LABELS_FILE) -> dict[str, Any]:
    scenarios = load(labels_file)
    items = [(s, e) for s in scenarios for e in s["explanations"]]
    with ThreadPoolExecutor(max_workers=8) as pool:
        verdicts = list(
            pool.map(lambda item: judge.judge(reference(item[0]), item[1]["text"]), items)
        )
    rows = [
        pair
        for (scenario, explanation), verdict in zip(items, verdicts, strict=True)
        for pair in pairs(scenario, explanation["labels"], verdict)
    ]
    return {
        "judge": verdicts[0].model,
        "checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "threshold": THRESHOLD,
        "cost": round(sum(v.cost for v in verdicts), 6),
        "questions": agreement(rows),
        "answers": {
            explanation["id"]: verdict.answers
            for (_, explanation), verdict in zip(items, verdicts, strict=True)
        },
    }


def validated_questions(result_file: Path = RESULT) -> set[str]:
    """The questions whose scores count. None count before the judge has been validated."""
    if not result_file.exists():
        return set()
    result = json.loads(result_file.read_text())
    return {q for q, report in result["questions"].items() if report["validated"]}


def main() -> None:
    result = validate(Judge())
    RESULT.write_text(json.dumps(result, indent=2) + "\n")
    print(f"Judge {result['judge']}, cost ${result['cost']:.4f}")
    print(f"{'Question':24} {'Kappa':>6} {'Labels':>6}  Status")
    for question, report in result["questions"].items():
        kappa = "n/a" if report["kappa"] is None else f"{report['kappa']:.2f}"
        status = "validated" if report["validated"] else "unvalidated"
        print(f"{question:24} {kappa:>6} {report['labels']:>6}  {status}")
    print(f"Written to {RESULT}")


if __name__ == "__main__":
    sys.exit(main())
