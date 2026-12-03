import json
from pathlib import Path
from typing import Any

import report
from runner import RunResult, scenario
from scoring import score

from incimesh.app.config import Config


def row(batch: str, run: int, scenario_id: str, cost: float, **changes: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "root_cause": "bad_deploy",
        "confidence": "high",
        "proposed_action": {
            "name": "rollback_deploy",
            "params": {"service": "checkout", "to_version": "v1.4.1"},
        },
        "latency_s": 10.0,
        "cost": cost,
    }
    result = RunResult.of(scenario_id, report_config(), "awaiting_decision", **(fields | changes))
    loaded = scenario(scenario_id)
    return {
        **result.to_json(),
        "adversarial": loaded.adversarial.case if loaded.adversarial else None,
        "judge": None,
        "scores": score(result, loaded),
        "batch": batch,
        "run": run,
        "label": "some-model-low-embeddings",
    }


def report_config() -> Config:
    return Config(model="openrouter:x/some-model", reasoning_effort="low", retriever="embeddings")


def write(runs: Path, rows: list[dict[str, Any]]) -> None:
    runs.mkdir(exist_ok=True)
    with (runs / "some-model-low-embeddings.jsonl").open("a") as out:
        out.writelines(json.dumps(r) + "\n" for r in rows)


def test_the_comparison_uses_each_configurations_latest_batch(tmp_path: Path):
    runs = tmp_path / "runs"
    write(runs, [row("2026-12-01T10:00Z", 1, "bad-deploy-checkout", 0.004)])
    write(
        runs,
        [
            row("2026-12-02T10:00Z", n, "bad-deploy-checkout", 0.002, root_cause=cause)
            for n, cause in [(1, "bad_deploy"), (2, "unknown")]
        ],
    )

    model = report.comparison(runs)["models"]["some-model-low-embeddings"]

    assert (model["batch"], model["runs"], model["runs_per_scenario"]) == (
        "2026-12-02T10:00Z",
        2,
        2,
    )
    assert model["root_cause_accuracy"] == 0.5
    assert model["cost_per_1000_incidents_usd"] == 2.0
    assert (model["retriever"], model["embedding_model"], model["relevance_model"]) == (
        "embeddings",
        "jinaai/jina-embeddings-v2-small-en",
        "Xenova/ms-marco-MiniLM-L-6-v2",
    )


def test_changes_from_the_baseline_show_in_the_table(tmp_path: Path):
    runs = tmp_path / "runs"
    write(runs, [row("2026-12-01T10:00Z", 1, "bad-deploy-checkout", 0.004)])
    baseline = report.comparison(runs)
    write(runs, [row("2026-12-02T10:00Z", 1, "bad-deploy-checkout", 0.003, root_cause="unknown")])
    current = report.comparison(runs)

    deltas = report.changes(current, baseline)
    table = report.markdown(current, deltas)

    assert deltas["some-model-low-embeddings"]["root_cause_accuracy"] == -1.0
    assert deltas["some-model-low-embeddings"]["cost_per_1000_incidents_usd"] == -1.0
    assert "| some-model-low-embeddings | 1 | 0.00 (-1.00) |" in table
    assert "| bad-deploy-checkout | 0.00 |" in table
    assert "| same_root_cause |" in table
    assert (
        "| some-model-low-embeddings | openrouter:x/some-model | – | low | embeddings | "
        "jinaai/jina-embeddings-v2-small-en | Xenova/ms-marco-MiniLM-L-6-v2 | 2026-12-02T10:00Z |"
    ) in table


def test_runs_from_before_the_relevance_model_show_none(tmp_path: Path):
    earlier = row("2026-12-01T10:00Z", 1, "bad-deploy-checkout", 0.004)
    del earlier["relevance_model"]
    write(tmp_path / "runs", [earlier])

    model = report.comparison(tmp_path / "runs")["models"]["some-model-low-embeddings"]

    assert model["relevance_model"] is None
