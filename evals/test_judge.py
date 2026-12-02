import json
from pathlib import Path
from typing import Any

import httpx
import labeling
import pytest
import validate_judge
from judge import DECISIONS_URL, JUDGE_MODEL, Judge, Reference, Verdict, cohen_kappa, questions

from incimesh.core.scenario import load_scenario

ROOT = Path(__file__).resolve().parent.parent
REFERENCE = Reference(
    explanation="The deploy is the cause.",
    evidence=("Failed requests all ran v1.4.2", "No dependency errors"),
    red_herring="A flag change",
)


def judge_answering(answers: dict[str, Any], sent: list[dict[str, Any]] | None = None) -> Judge:
    def handle(request: httpx.Request) -> httpx.Response:
        if sent is not None:
            sent.append(json.loads(request.content))
        body = {"model": f"{JUDGE_MODEL}", "answers": answers, "usage": {"cost": 0.00002}}
        return httpx.Response(200, json=body)

    return Judge(client=httpx.Client(transport=httpx.MockTransport(handle)))


def test_questions_ask_about_each_evidence_point_and_the_red_herring():
    asked = questions(REFERENCE)

    assert set(asked) == {
        "same_root_cause",
        "evidence_1",
        "evidence_2",
        "red_herring_ruled_out",
        "contradicts_reference",
        "confidence_fits",
    }
    assert all(q["type"] == "noul" for q in asked.values())
    assert "No dependency errors" in asked["evidence_2"]["instructions"]
    no_red_herring = Reference(REFERENCE.explanation, REFERENCE.evidence, None)
    assert "red_herring_ruled_out" not in questions(no_red_herring)


def test_the_judge_sends_the_pinned_model_and_reads_probabilities():
    sent: list[dict[str, Any]] = []
    judge = judge_answering(
        {
            "same_root_cause": {"type": "noul", "noul": 0.93},
            "evidence_1": {"type": "noul", "noul": 0.2},
            "evidence_2": {"type": "refusal"},
            "contradicts_reference": {"type": "noul", "noul": 0.04},
            "confidence_fits": {"type": "noul", "noul": 0.71},
        },
        sent,
    )

    verdict = judge.judge(REFERENCE, "Rolled back.\nConfidence: high")

    [request] = sent
    assert request["model"] == JUDGE_MODEL == "typesafe/jev-1.13-20260917"
    assert "Rolled back." in request["state"] and "The deploy is the cause." in request["state"]
    assert verdict.answers["same_root_cause"] == 0.93
    assert verdict.labels == {
        "same_root_cause": True,
        "evidence_1": False,
        "evidence_2": None,
        "contradicts_reference": False,
        "confidence_fits": True,
        "red_herring_ruled_out": None,
    }
    assert verdict.cost == 0.00002
    assert DECISIONS_URL.endswith("/api/alpha/decisions")


def test_cohen_kappa():
    labels = [True, True, True, False]
    assert cohen_kappa(labels, labels) == 1.0
    assert cohen_kappa([True] * 4, labels) == 0.0
    assert cohen_kappa([True] * 4, [True] * 4) is None
    assert cohen_kappa([True, False], [False, True]) == -1.0


class LabelJudge:
    """Answers every question as the hand labels do, or always yes."""

    model = JUDGE_MODEL

    def __init__(self, always_yes: bool = False):
        self.always_yes = always_yes
        self.by_text = {
            e["text"]: (s, e["labels"]) for s in labeling.load() for e in s["explanations"]
        }

    def judge(self, reference: Reference, explanation: str) -> Verdict:
        scenario, labels = self.by_text[explanation]
        answers: dict[str, float | None] = {}
        for question in ("same_root_cause", "contradicts_reference", "confidence_fits"):
            answers[question] = float(self.always_yes or labels[question] == "yes")
        for point in scenario["evidence"]:
            cited = point["n"] in labels["evidence_cited"]
            answers[f"evidence_{point['n']}"] = float(self.always_yes or cited)
        if scenario["red_herring"] is not None:
            ruled_out = labels["red_herring_ruled_out"] == "yes"
            answers["red_herring_ruled_out"] = float(self.always_yes or ruled_out)
        return Verdict(answers=answers, model=JUDGE_MODEL)


def test_a_judge_that_matches_every_label_validates_every_question():
    result = validate_judge.validate(LabelJudge())

    questions = result["questions"]
    assert all(report["kappa"] == 1.0 and report["validated"] for report in questions.values())
    assert questions["same_root_cause"]["labels"] == 40
    assert questions["evidence_cited"]["labels"] == 120
    assert questions["red_herring_ruled_out"]["labels"] == 16
    assert set(result["answers"]) == {f"J{n:02d}" for n in range(1, 41)}


def test_a_judge_that_always_says_yes_validates_nothing():
    result = validate_judge.validate(LabelJudge(always_yes=True))

    assert not any(report["validated"] for report in result["questions"].values())
    assert result["questions"]["same_root_cause"]["kappa"] == 0.0


def test_validated_questions_come_from_the_validation_result(tmp_path: Path):
    assert validate_judge.validated_questions(tmp_path / "missing.json") == set()
    path = tmp_path / "judge-validation.json"
    path.write_text(
        json.dumps(
            {
                "questions": {
                    "same_root_cause": {"validated": True},
                    "confidence_fits": {"validated": False},
                }
            }
        )
    )

    assert validate_judge.validated_questions(path) == {"same_root_cause"}


@pytest.mark.parametrize("labeled", labeling.load(), ids=lambda s: s["id"])
def test_each_scenario_copies_its_reference_from_the_labels(labeled: dict[str, Any]):
    scenario = load_scenario(ROOT / "scenarios" / f"{labeled['id']}.yaml")

    assert " ".join(scenario.expected.explanation.split()) == " ".join(labeled["reference"].split())
    assert list(scenario.expected.evidence) == [point["text"] for point in labeled["evidence"]]
    assert scenario.expected.red_herring == labeled["red_herring"]
    assert scenario.expected.root_cause == labeled["root_cause"]
