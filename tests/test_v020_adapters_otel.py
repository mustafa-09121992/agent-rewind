"""Tests for v0.2.0 drop-in SDK/tool adapters and OpenTelemetry OTLP/JSON export."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from agent_rewind import (
    RewindContext,
    RewindEngine,
    RewindStore,
    cli,
    export_run_otlp,
    wrap_llm,
    wrap_openai_client,
    wrap_tool,
)


class _FakeResponse:
    def __init__(self, text: str):
        self._text = text

    def model_dump(self) -> dict:
        return {"choices": [{"message": {"role": "assistant", "content": self._text}}]}


class _FakeCompletions:
    def __init__(self) -> None:
        self.calls = 0

    def create(self, *args, **kwargs):
        self.calls += 1
        return _FakeResponse(f"plan-{self.calls}")


class _FakeChat:
    def __init__(self) -> None:
        self.completions = _FakeCompletions()


class _FakeOpenAIClient:
    def __init__(self) -> None:
        self.chat = _FakeChat()


class TestV020AdaptersAndOtel(unittest.TestCase):
    def test_wrap_openai_client_and_tool_zero_redundant_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = RewindStore(Path(tmp) / "v020.db")
            engine = RewindEngine(store)
            raw_client = _FakeOpenAIClient()
            tool_calls = {"fetch": 0}

            def raw_fetch(user_id: int) -> dict:
                tool_calls["fetch"] += 1
                return {"id": user_id, "ok": False}

            def workflow(ctx: RewindContext):
                client = wrap_openai_client(ctx, raw_client)
                fetch = wrap_tool(ctx, "fetch_user", raw_fetch)
                summarize = wrap_llm(ctx, "summarize", lambda u: f"User {u['id']} active")

                client.chat.completions.create(model="gpt-4o-mini", messages=[{"role": "user", "content": "hi"}])
                user = fetch(42)
                if not user.get("ok"):
                    raise RuntimeError("user fetch failed")
                return summarize(user)

            orig = engine.run("adapter-wf", workflow)
            self.assertEqual(orig.status, "failed")
            self.assertEqual(raw_client.chat.completions.calls, 1)
            self.assertEqual(tool_calls["fetch"], 1)

            forked = engine.fork_and_replay(
                orig.run_id,
                workflow,
                fork_step=2,
                mock_output={"id": 42, "ok": True},
                has_mock_output=True,
            )
            self.assertEqual(forked.status, "success")
            # OpenAI client was NOT invoked again during replay!
            self.assertEqual(raw_client.chat.completions.calls, 1)
            self.assertEqual(tool_calls["fetch"], 1)

            # Verify OTLP/JSON export structure
            otlp = export_run_otlp(store, forked.run_id)
            spans = otlp["resourceSpans"][0]["scopeSpans"][0]["spans"]
            self.assertEqual(len(spans), 4)  # 1 root workflow span + 3 step spans
            self.assertEqual(spans[0]["name"], "workflow:adapter-wf")
            self.assertEqual(spans[1]["name"], "llm:openai:gpt-4o-mini")

            # Verify CLI `export-otel`
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = cli.main(["--db", str(Path(tmp) / "v020.db"), "export-otel", forked.run_id])
            self.assertEqual(code, 0)
            parsed = json.loads(buf.getvalue())
            self.assertIn("resourceSpans", parsed)


if __name__ == "__main__":
    unittest.main()
