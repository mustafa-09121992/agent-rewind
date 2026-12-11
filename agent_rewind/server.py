"""Zero-dependency HTTP server for the agent-rewind Time-Travel Inspector."""

from __future__ import annotations

import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from .demo import release_agent_workflow
from .engine import RewindContext, RewindEngine
from .store import RewindStore

STATIC_HTML = Path(__file__).resolve().parent / "static" / "index.html"


def create_server(
    store: RewindStore,
    *,
    workflow_fn: Callable[[RewindContext], Any] = release_agent_workflow,
    host: str = "127.0.0.1",
    port: int = 8098,
) -> ThreadingHTTPServer:
    engine = RewindEngine(store)

    class RewindHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, payload: Any, status: int = 200) -> None:
            body = json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path in ("/", "/index.html"):
                html = STATIC_HTML.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return

            if parsed.path == "/api/runs":
                runs = [r.to_dict() for r in store.list_runs()]
                self._send_json({"runs": runs})
                return

            if parsed.path.startswith("/api/runs/"):
                run_id = parsed.path.split("/api/runs/", 1)[1].strip("/")
                try:
                    run = store.get_run(run_id)
                    steps = [s.to_dict() for s in store.get_steps(run_id)]
                    self._send_json({"run": run.to_dict(), "steps": steps})
                except KeyError as exc:
                    self._send_json({"error": str(exc)}, status=404)
                return

            self._send_json({"error": "Not found"}, status=404)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            try:
                body = self._read_json()
            except json.JSONDecodeError:
                self._send_json({"error": "Invalid JSON body"}, status=400)
                return

            if parsed.path == "/api/fork":
                try:
                    child = engine.fork_and_replay(
                        str(body["parent_run_id"]),
                        workflow_fn,
                        fork_step=int(body["fork_step"]),
                        mock_output=body.get("mock_output"),
                        has_mock_output="mock_output" in body,
                        state_patch=body.get("state_patch") or None,
                    )
                    steps = [s.to_dict() for s in store.get_steps(child.run_id)]
                    self._send_json({"run": child.to_dict(), "steps": steps}, status=201)
                except (KeyError, ValueError) as exc:
                    self._send_json({"error": str(exc)}, status=400)
                return

            self._send_json({"error": "Not found"}, status=404)

    return ThreadingHTTPServer((host, port), RewindHandler)
