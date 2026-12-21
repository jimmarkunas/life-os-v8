#!/usr/bin/env python3
"""Smoke service for the isolated V8 test deploy: GET /health on 127.0.0.1:18910."""
import json
import os
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

HOST = "127.0.0.1"
PORT = 18910
REVISION_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "REVISION")
LAST_START_FILE = os.path.expanduser("~/v8-acceptance/data/last_start")


def read_revision(path=REVISION_FILE):
    try:
        with open(path, encoding="utf-8") as handle:
            value = handle.read().strip()
        return value or "unknown"
    except OSError:
        return "unknown"


def health_payload(revision_path=REVISION_FILE):
    return {"ok": True, "sha": read_revision(revision_path), "version": "1"}


def route(path, revision_path=REVISION_FILE):
    """Return (status, body bytes) for a request path."""
    if path == "/health":
        return 200, json.dumps(health_payload(revision_path)).encode("utf-8")
    return 404, json.dumps({"ok": False, "error": "not found"}).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        status, body = route(self.path)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass


def main():
    try:
        with open(LAST_START_FILE, "w", encoding="utf-8") as handle:
            handle.write(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) + "\n")
    except OSError:
        pass
    HTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
