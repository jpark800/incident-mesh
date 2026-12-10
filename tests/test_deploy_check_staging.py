import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from incimesh.deploy.check_staging import CheckFailed, check, main

COMMIT = "0123456789abcdef"
PAGE = '<html><script type="module" crossorigin src="/assets/index-abc.js"></script></html>'


class Staging:
    """A fake staging: what each path answers."""

    def __init__(self) -> None:
        self.commit = COMMIT
        self.page = PAGE
        self.missing: set[str] = set()

    def answer(self, path: str) -> tuple[int, str, bytes]:
        if path in self.missing:
            return 404, "text/plain", b"not found"
        if path == "/api/health":
            body = {"status": "ok", "profile": "aws", "sources": [], "commit": self.commit}
            return 200, "application/json", json.dumps(body).encode()
        if path == "/":
            return 200, "text/html; charset=utf-8", self.page.encode()
        if path == "/config.json":
            return 200, "application/json", b'{"auth": {"authority": "x", "client_id": "y"}}'
        if path.startswith("/assets/"):
            return 200, "text/javascript", b"// app"
        return 404, "text/plain", b"not found"


@pytest.fixture
def staging() -> Iterator[tuple[Staging, str]]:
    fake = Staging()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            status, kind, body = fake.answer(self.path)
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield fake, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_passes_when_staging_runs_the_commit(staging: tuple[Staging, str]):
    _, url = staging

    assert check(url, url, COMMIT, wait=0) == [
        "The API reports the commit",
        "The public link's API reports the commit",
        "The dashboard, its scripts and its settings load",
    ]


def test_waits_for_the_commit_then_gives_up(staging: tuple[Staging, str]):
    fake, url = staging
    fake.commit = "older"
    waits: list[float] = []

    with pytest.raises(CheckFailed, match="commit 'older', not '0123456789abcdef'"):
        check(url, url, COMMIT, wait=0.2, sleep=waits.append)
    assert waits


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"page": "<html>no scripts</html>"}, "loads no script"),
        ({"missing": {"/assets/index-abc.js"}}, "index-abc.js"),
        ({"missing": {"/config.json"}}, "config.json"),
    ],
)
def test_fails_when_the_dashboard_does_not_load(
    staging: tuple[Staging, str], change: dict[str, object], message: str
):
    fake, url = staging
    for name, value in change.items():
        setattr(fake, name, value)

    with pytest.raises(CheckFailed, match=message):
        check(url, url, COMMIT, wait=0)


def test_main_reports_each_check(staging: tuple[Staging, str], capsys: pytest.CaptureFixture[str]):
    _, url = staging

    assert main([url, f"{url}/", COMMIT]) == 0
    assert capsys.readouterr().out.count("passed.") == 3
    assert main([url]) == 2
