"""Offline fake OpenAI-compatible endpoint for the one-command demo.

No GPU, no model, no network beyond loopback: every POST gets the same
fixed SSE stream (three content chunks, then finish + usage), shaped
exactly like the stub server in tests/conftest.py and the standalone
scripts/fake_openai_server.py. The point is to prove the
run -> report -> gate chain end to end; the numbers it produces are the
stub's scripted delays, not any model's performance.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# (delay before this chunk in seconds, raw SSE bytes) -- mirrors the
# "normal" scenario in tests/conftest.py.
CHUNKS: list[tuple[float, bytes]] = [
    (0.06, b'data: {"choices":[{"delta":{"content":"a"}}]}\n\n'),
    (0.02, b'data: {"choices":[{"delta":{"content":"b"}}]}\n\n'),
    (0.02, b'data: {"choices":[{"delta":{"content":"c"}}]}\n\n'),
    (
        0.00,
        b'data: {"choices":[{"delta":{},"finish_reason":"stop"}],'
        b'"usage":{"prompt_tokens":7,"completion_tokens":5}}\n\n',
    ),
    (0.00, b"data: [DONE]\n\n"),
]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep the demo terminal clean
        pass

    def do_GET(self):  # health probe: GET /health -> {"status": "ok"}
        body = json.dumps({"status": "ok", "model": "fake-offline"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)  # drain the request body, ignore it
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        for delay, chunk in CHUNKS:
            if delay:
                time.sleep(delay)
            self.wfile.write(chunk)
            self.wfile.flush()


def start_fake_server(host: str = "127.0.0.1", port: int = 0):
    """Bind (ephemeral by default) and serve in a daemon thread."""
    server = ThreadingHTTPServer((host, port), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def stop_fake_server(server: ThreadingHTTPServer, thread: threading.Thread) -> None:
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)
