# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml"]
# ///
"""Labeling page for the judge's hand labels.

Run: uv run evals/labeling.py [labels-file]
Every answer is saved to the labels file as soon as it is clicked.
"""

import contextlib
import json
import re
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import yaml

LABELS_FILE = Path(__file__).resolve().parent.parent / "data" / "evals" / "judge-labels.yaml"
PAGE = Path(__file__).with_name("labeling.html")
KEYS = (
    "same_root_cause",
    "evidence_cited",
    "red_herring_ruled_out",
    "contradicts_reference",
    "confidence_fits",
)


def normalize(value):
    # YAML 1.1 reads yes and no as booleans.
    if value is True:
        return "yes"
    if value is False:
        return "no"
    return value


def load(path=LABELS_FILE):
    data = yaml.safe_load(path.read_text())
    return [
        {
            "id": scenario["id"],
            "number": scenario["number"],
            "root_cause": scenario["root_cause"],
            "reference": scenario["reference"].strip(),
            "evidence": [{"n": n, "text": text} for n, text in scenario["evidence"].items()],
            "red_herring": scenario["red_herring"],
            "explanations": [
                {
                    "id": explanation["id"],
                    "text": explanation["text"].rstrip(),
                    "labels": {key: normalize(explanation["labels"][key]) for key in KEYS},
                }
                for explanation in scenario["explanations"]
            ],
        }
        for scenario in data["scenarios"]
    ]


def is_valid(value):
    return value in (None, "yes", "no", "n/a") or (
        isinstance(value, list) and all(isinstance(n, int) for n in value)
    )


def format_value(value):
    if value is None:
        return ""
    if isinstance(value, list):
        return " [" + ", ".join(str(n) for n in value) + "]"
    return f" {value}"


def save(item_id, labels, path=LABELS_FILE):
    """Rewrite only this explanation's label lines, so comments and layout stay as they are."""
    lines = path.read_text().splitlines(keepends=True)
    i = next(n for n, line in enumerate(lines) if line.strip() == f"- id: {item_id}")
    remaining: set[str] = set(KEYS)
    while remaining:
        i += 1
        match = re.match(r"(\s+)(\w+):", lines[i])
        if match and match[2] in remaining:
            lines[i] = f"{match[1]}{match[2]}:{format_value(labels[match[2]])}\n"
            remaining.remove(match[2])
    path.write_text("".join(lines))


class Handler(BaseHTTPRequestHandler):
    labels_file = LABELS_FILE

    def do_GET(self):
        if self.path == "/data":
            body = json.dumps({"scenarios": load(self.labels_file)}).encode()
            self.reply(200, "application/json", body)
        else:
            self.reply(200, "text/html; charset=utf-8", PAGE.read_bytes())

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        labels = request["labels"]
        if set(labels) != set(KEYS) or not all(is_valid(v) for v in labels.values()):
            self.reply(400, "text/plain", b"Invalid answer")
            return
        save(request["id"], labels, self.labels_file)
        self.reply(200, "text/plain", b"Saved")

    def reply(self, status, content_type, body):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


def main():
    if len(sys.argv) > 1:
        Handler.labels_file = Path(sys.argv[1]).resolve()
    server = HTTPServer(("127.0.0.1", 0), Handler)
    url = f"http://127.0.0.1:{server.server_port}"
    print(f"Labeling {Handler.labels_file}\nOpen {url} (Ctrl+C to stop)")
    webbrowser.open(url)
    with contextlib.suppress(KeyboardInterrupt):
        server.serve_forever()


if __name__ == "__main__":
    main()
