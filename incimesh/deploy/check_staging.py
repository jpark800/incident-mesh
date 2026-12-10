"""After a deploy, check that staging runs it (#157): the API reports the deployed commit, both
directly and through the public link, and the dashboard loads from the public link with its
scripts and its settings. Tries again for a while, since a function takes a moment to switch.

    python -m incimesh.deploy.check_staging API_URL DASHBOARD_URL COMMIT
"""

import json
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from typing import Any

WAIT_SECONDS = 180.0
SCRIPT = re.compile(r'<script[^>]+src="(/assets/[^"]+\.js)"')


class CheckFailed(Exception):
    pass


def fetch(url: str) -> tuple[str, str]:
    """The response's content type and body; CheckFailed on an error or a status other than 200."""
    request = urllib.request.Request(url, headers={"Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body: bytes = response.read()
            return response.headers.get("Content-Type", ""), body.decode()
    except (urllib.error.URLError, TimeoutError) as error:
        raise CheckFailed(f"{url}: {error}") from error


def health(url: str, commit: str) -> None:
    _, body = fetch(f"{url}/api/health")
    report: dict[str, Any] = json.loads(body)
    if report.get("status") != "ok":
        raise CheckFailed(f"{url}/api/health: status {report.get('status')!r}")
    if report.get("commit") != commit:
        raise CheckFailed(f"{url}/api/health: commit {report.get('commit')!r}, not {commit!r}")


def dashboard(url: str) -> None:
    kind, page = fetch(f"{url}/")
    if not kind.startswith("text/html"):
        raise CheckFailed(f"{url}/: {kind or 'no content type'}, not a page")
    scripts = SCRIPT.findall(page)
    if not scripts:
        raise CheckFailed(f"{url}/: the page loads no script from /assets/")
    for script in scripts:
        fetch(f"{url}{script}")
    _, settings = fetch(f"{url}/config.json")
    if "auth" not in json.loads(settings):
        raise CheckFailed(f"{url}/config.json: no sign-in settings")


def check(
    api: str,
    public: str,
    commit: str,
    wait: float = WAIT_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> list[str]:
    """Each check that passed, in order. Raises the last failure once `wait` seconds are up."""
    checks: list[tuple[str, Callable[[], None]]] = [
        ("The API reports the commit", lambda: health(api, commit)),
        ("The public link's API reports the commit", lambda: health(public, commit)),
        ("The dashboard, its scripts and its settings load", lambda: dashboard(public)),
    ]
    deadline = time.monotonic() + wait
    passed: list[str] = []
    for name, run in checks:
        while True:
            try:
                run()
                break
            except CheckFailed:
                if time.monotonic() >= deadline:
                    raise
                sleep(5)
        passed.append(name)
    return passed


def main(argv: Sequence[str]) -> int:
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    api, public, commit = (value.rstrip("/") for value in argv)
    try:
        for name in check(api, public, commit):
            print(f"{name}: passed.")
    except CheckFailed as failure:
        print(f"Failed: {failure}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
