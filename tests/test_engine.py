"""Deterministic integration tests for agent-rewind SQLite WAL store & fork-and-replay engine."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_rewind.demo import release_agent_workflow
from agent_rewind.engine import RewindContext, RewindEngine
from agent_rewind.store import RewindStore


class TestRewindEngine(unittest.TestCase):
    def test_zero_redundant_calls_before_fork_step(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = RewindStore(Path(tmp) / "trace.db")
            engine = RewindEngine(store)
            call_counts = {"llm1": 0, "tool1": 0, "llm2": 0}

            def workflow(ctx: RewindContext):
                plan = ctx.llm_call("llm1", "plan", lambda: (call_counts.__setitem__("llm1", call_counts["llm1"] + 1) or {"step": "fetch"}))
                data = ctx.tool_call("tool1", plan, lambda: (call_counts.__setitem__("tool1", call_counts["tool1"] + 1) or {"ok": False}))
                if not data["ok"]:
                    raise RuntimeError("tool1 returned ok=False")
                return ctx.llm_call("llm2", data, lambda: (call_counts.__setitem__("llm2", call_counts["llm2"] + 1) or "DONE"))

            # Initial failing run
            orig = engine.run("demo", workflow)
            self.assertEqual(orig.status, "failed")
            self.assertEqual(call_counts, {"llm1": 1, "tool1": 1, "llm2": 0})

            # Fork at step 2 with mocked tool1 output -> llm1 MUST NOT be called again!
            forked = engine.fork_and_replay(
                orig.run_id,
                workflow,
                fork_step=2,
                mock_output={"ok": True},
                has_mock_output=True,
            )
            self.assertEqual(forked.status, "success")
            self.assertEqual(forked.parent_run_id, orig.run_id)
            self.assertEqual(forked.fork_step, 2)
            self.assertEqual(call_counts, {"llm1": 1, "tool1": 1, "llm2": 1})

            steps = store.get_steps(forked.run_id)
            self.assertTrue(steps[0].replayed)
            self.assertTrue(steps[1].overridden)
            self.assertFalse(steps[2].replayed)

            diff = engine.diff_runs(orig.run_id, forked.run_id)
            self.assertFalse(diff["steps"][0]["changed"])
            self.assertTrue(diff["steps"][1]["changed"])

    def test_release_agent_demo_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = RewindStore(Path(tmp) / "demo.db")
            engine = RewindEngine(store)
            r1 = engine.run("release-agent", release_agent_workflow)
            self.assertEqual(r1.status, "failed")
            self.assertEqual(r1.step_count, 4)

            r2 = engine.fork_and_replay(
                r1.run_id,
                release_agent_workflow,
                fork_step=4,
                mock_output={"compatible": True, "breaking_column": None},
                has_mock_output=True,
            )
            self.assertEqual(r2.status, "success")
            self.assertEqual(r2.step_count, 6)


if __name__ == "__main__":
    unittest.main()
