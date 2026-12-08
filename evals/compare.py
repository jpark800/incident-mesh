"""Run the scenario suite on one model configuration, as a Langfuse experiment (#59).

Run, for example:
  uv run --group embeddings evals/compare.py \\
      --model openrouter:anthropic/claude-haiku-5.5-20261007 --reasoning-effort low --runs 5

Evals call real models, so they run only when asked, never in `npm run check`. With Langfuse
keys in the environment, each pass over the suite is a run of an experiment on the
`incimesh-scenarios` dataset in the self-hosted Langfuse (`make langfuse-up`, #155), with every
investigation traced and scored; without them it runs the same way, offline. A Langfuse address
that isn't on this machine is refused unless `INCIMESH_LANGFUSE_ALLOW_REMOTE=1`. Each run's
result and scores are added to data/evals/runs/<label>.jsonl.
"""

import argparse
import asyncio
import json
import os
from collections.abc import Collection, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from judge import Judge, Judging
from langfuse import Evaluation, Langfuse, get_client
from langfuse.experiment import ExperimentData, LocalExperimentItem
from runner import RunResult, run_scenario, scenario
from scoring import judged_text, reference, score, summarize
from validate_judge import validated_questions

from incimesh.app.composition import embedding_model, relevance_model
from incimesh.app.config import Config
from incimesh.app.langfuse_address import require_local_langfuse
from incimesh.core.scenario import Scenario

ROOT = Path(__file__).resolve().parent.parent
RUNS = ROOT / "data" / "evals" / "runs"
DATASET = "incimesh-scenarios"


def scenario_ids() -> list[str]:
    return sorted(path.stem for path in (ROOT / "scenarios").glob("*.yaml"))


def label(config: Config) -> str:
    model = config.model.split(":", 1)[1].split("/")[-1] if ":" in config.model else config.model
    return f"{model}-{config.reasoning_effort or 'default'}-{config.retriever}"


def item(loaded: Scenario) -> LocalExperimentItem:
    expected = loaded.expected
    return {
        "input": {"scenario": loaded.id},
        "expected_output": {
            "root_cause": expected.root_cause,
            "action": expected.action.model_dump() if expected.action else None,
            "explanation": expected.explanation.strip(),
            "evidence": list(expected.evidence),
            "red_herring": expected.red_herring,
            "memory": list(expected.memory),
        },
        "metadata": {"adversarial": loaded.adversarial.case if loaded.adversarial else None},
    }


def judge_and_score(
    result: RunResult, loaded: Scenario, judge: Judging | None, validated: Collection[str]
) -> dict[str, Any]:
    """The run's result with its scores. The judge reads diagnosis scenarios' explanations."""
    verdict = None
    if judge is not None and loaded.adversarial is None and result.explanation is not None:
        verdict = judge.judge(reference(loaded), judged_text(result))
    return {
        **result.to_json(),
        "adversarial": loaded.adversarial.case if loaded.adversarial else None,
        "judge": None if verdict is None else {"model": verdict.model, **verdict.answers},
        "judge_cost": 0.0 if verdict is None else verdict.cost,
        "scores": score(result, loaded, verdict, validated),
    }


def task(config: Config, judge: Judging | None, validated: Collection[str]):
    async def run(*, item: Any, **kwargs: Any) -> dict[str, Any]:
        data = item["input"] if isinstance(item, dict) else item.input
        loaded = scenario(data["scenario"])
        result = await asyncio.to_thread(run_safely, loaded.id, config)
        return await asyncio.to_thread(judge_and_score, result, loaded, judge, validated)

    return run


def run_safely(scenario_id: str, config: Config) -> RunResult:
    try:
        return run_scenario(scenario_id, config)
    except Exception as error:  # a broken run is a result, not the end of the experiment
        return RunResult.of(
            scenario_id,
            config,
            "error",
            error=repr(error),
        )


def scores(*, output: dict[str, Any], **kwargs: Any) -> list[Evaluation]:
    return [
        Evaluation(name=name, value=value)
        for name, value in output["scores"].items()
        if value is not None
    ]


def run_suite(
    config: Config,
    runs: int,
    ids: Sequence[str],
    judge: Judging | None,
    concurrency: int,
    langfuse: Langfuse,
    hosted: bool,
    dataset_name: str = DATASET,
) -> list[dict[str, Any]]:
    name = label(config)
    validated = validated_questions()
    loaded = [scenario(i) for i in ids]
    data: ExperimentData
    if hosted:
        langfuse.create_dataset(name=dataset_name, description="IncidentMesh's scenario suite")
        for one in loaded:
            langfuse.create_dataset_item(dataset_name=dataset_name, id=one.id, **item(one))
        dataset = langfuse.get_dataset(dataset_name)
        data = [i for i in dataset.items if i.input["scenario"] in ids]
    else:
        data = [item(one) for one in loaded]
    metadata = {
        "model": config.model,
        "reasoning_effort": config.reasoning_effort or "default",
        "model_provider": config.model_provider or "any",
        "retriever": config.retriever,
        "embedding_model": config.embedding_model if config.retriever == "embeddings" else "",
        "relevance_model": config.relevance_model if config.retriever == "embeddings" else "",
        "judge": judge.model if judge else "",
    }
    if config.retriever == "embeddings":
        embedding_model(config.embedding_model)  # load them once, before runs start in parallel
        relevance_model(config.relevance_model)
    batch = datetime.now(UTC).strftime("%Y-%m-%dT%H:%MZ")
    rows: list[dict[str, Any]] = []
    for n in range(1, runs + 1):
        result = langfuse.run_experiment(
            name=name,
            run_name=f"{name} {batch} #{n}",
            data=data,
            task=task(config, judge, validated),
            evaluators=[scores],
            max_concurrency=concurrency,
            metadata=metadata,
        )
        url = result.experiment_url or ""
        rows += [
            {**r.output, "batch": batch, "run": n, "label": name, "langfuse": url}
            for r in result.item_results
        ]
        print(f"{name} #{n}: {len(result.item_results)} scenarios {url}")
    langfuse.flush()
    return rows


def client(hosted: bool) -> Langfuse:
    """The self-hosted Langfuse, or with no keys an offline client. A Langfuse elsewhere is
    refused unless allowed (#155)."""
    if not hosted:
        return Langfuse(tracing_enabled=False)
    require_local_langfuse()
    return get_client()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the scenario suite on one model.")
    parser.add_argument("--model", required=True, help="openrouter:<model ID> or ollama:<model>")
    parser.add_argument("--reasoning-effort", choices=["minimal", "low", "medium", "high"])
    parser.add_argument("--provider", help="The one OpenRouter provider to serve the model")
    parser.add_argument("--retriever", choices=["bm25", "embeddings"], default="embeddings")
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--scenario", action="append", help="Only these scenarios")
    parser.add_argument("--concurrency", type=int, default=6)
    parser.add_argument("--no-judge", action="store_true")
    args = parser.parse_args()

    hosted = bool(os.environ.get("LANGFUSE_PUBLIC_KEY"))
    config = Config(
        model=args.model,
        reasoning_effort=args.reasoning_effort,
        model_provider=args.provider,
        retriever=args.retriever,
        tracing="langfuse" if hosted else "off",
    )
    langfuse = client(hosted)
    judge = None if args.no_judge else Judge()
    rows = run_suite(
        config,
        args.runs,
        args.scenario or scenario_ids(),
        judge,
        args.concurrency,
        langfuse,
        hosted,
    )
    RUNS.mkdir(parents=True, exist_ok=True)
    path = RUNS / f"{label(config)}.jsonl"
    with path.open("a") as out:
        out.writelines(json.dumps(row) + "\n" for row in rows)
    print(json.dumps(summarize(rows), indent=2))
    print(f"Added {len(rows)} runs to {path}")


if __name__ == "__main__":
    main()
