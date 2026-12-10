from pathlib import Path

import pytest

from incimesh.deploy.compat import main


def test_one_side_writes_and_the_other_finishes(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    assert main(["write", str(tmp_path)]) == 0
    assert main(["finish", str(tmp_path)]) == 0

    out = capsys.readouterr().out
    assert "waiting for approval" in out
    assert "Read everything and finished" in out


def test_finish_needs_an_incident_waiting(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    assert main(["finish", str(tmp_path)]) == 1
    assert "found 0" in capsys.readouterr().err


def test_usage(capsys: pytest.CaptureFixture[str]):
    assert main(["read", "x"]) == 2
