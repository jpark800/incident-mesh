import json
import shutil
import threading
import urllib.error
import urllib.request
from http.server import HTTPServer

import labeling
import pytest


@pytest.fixture
def labels_file(tmp_path):
    path = tmp_path / "judge-labels.yaml"
    shutil.copy(labeling.LABELS_FILE, path)
    return path


def explanations(path):
    return {e["id"]: e for s in labeling.load(path) for e in s["explanations"]}


def test_save_changes_only_that_explanations_labels(labels_file):
    before_text = labels_file.read_text()
    before = explanations(labels_file)
    labels = {
        "same_root_cause": "yes",
        "evidence_cited": [1, 3],
        "red_herring_ruled_out": "n/a",
        "contradicts_reference": "no",
        "confidence_fits": None,
    }

    labeling.save("J02", labels, labels_file)

    after = explanations(labels_file)
    assert after["J02"]["labels"] == labels
    assert {k: v for k, v in after.items() if k != "J02"} == {
        k: v for k, v in before.items() if k != "J02"
    }
    pairs = zip(before_text.splitlines(), labels_file.read_text().splitlines(), strict=True)
    changed = [a for a, b in pairs if a != b]
    assert len(changed) <= 5


def test_none_cited_and_cleared_answers_round_trip(labels_file):
    labels = {
        "same_root_cause": "no",
        "evidence_cited": [],
        "red_herring_ruled_out": "yes",
        "contradicts_reference": None,
        "confidence_fits": "no",
    }

    labeling.save("J15", labels, labels_file)

    assert explanations(labels_file)["J15"]["labels"] == labels


@pytest.mark.parametrize("value", ["maybe", "yes\nsame_root_cause: no", [1, "2"], 3])
def test_rejects_answers_the_file_cannot_hold(value):
    assert not labeling.is_valid(value)


def test_server_serves_the_page_and_saves_answers(labels_file, monkeypatch):
    monkeypatch.setattr(labeling.Handler, "labels_file", labels_file)
    server = HTTPServer(("127.0.0.1", 0), labeling.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    labels = dict.fromkeys(labeling.KEYS) | {
        "same_root_cause": "yes",
        "red_herring_ruled_out": "n/a",
    }

    def post(body):
        request = urllib.request.Request(
            f"{base}/labels", data=json.dumps(body).encode(), method="POST"
        )
        return urllib.request.urlopen(request)

    try:
        page = urllib.request.urlopen(base).read().decode()
        data = json.load(urllib.request.urlopen(f"{base}/data"))
        post({"id": "J01", "labels": labels})
        with pytest.raises(urllib.error.HTTPError) as rejected:
            post({"id": "J01", "labels": labels | {"confidence_fits": "maybe"}})
    finally:
        server.shutdown()

    assert "<title>Judge labels</title>" in page
    assert sum(len(s["explanations"]) for s in data["scenarios"]) == 40
    assert rejected.value.code == 400
    assert explanations(labels_file)["J01"]["labels"] == labels
