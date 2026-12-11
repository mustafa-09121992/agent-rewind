"""CLI, benchmark, and HTTP Inspector server tests for agent-rewind."""

from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path

from agent_rewind import cli
from agent_rewind.demo import seed_demo_runs
from agent_rewind.server import create_server
from agent_rewind.store import RewindStore


class TestCLIAndServer(unittest.TestCase):
    def test_cli_demo_runs_inspect_bench(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "test.db")
            self.assertEqual(cli.main(["--db", db, "demo"]), 0)

            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(cli.main(["--db", db, "runs", "--json"]), 0)
            runs = json.loads(buf.getvalue())
            self.assertEqual(len(runs), 2)

            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                self.assertEqual(cli.main(["bench", "--steps", "50"]), 0)
            self.assertIn("Replay throughput", buf2.getvalue())

    def test_http_inspector_and_fork_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = RewindStore(Path(tmp) / "srv.db")
            ids = seed_demo_runs(store)
            server = create_server(store, host="127.0.0.1", port=0)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertIn("agent-rewind", resp.read().decode("utf-8"))

                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/runs") as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(len(data["runs"]), 2)

                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/fork",
                    data=json.dumps(
                        {
                            "parent_run_id": ids["original_run_id"],
                            "fork_step": 4,
                            "mock_output": {"compatible": True, "breaking_column": None},
                        }
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req) as resp:
                    forked = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(forked["run"]["status"], "success")
                    self.assertEqual(len(forked["steps"]), 6)
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
