from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(HERE))

from agent_demo import run_buggy_agent, run_fixed_agent
from agent_rewind import RewindStore
from sentry_tracer import AgentSentryTracer


class TestSentryAgentChallengeDemo(unittest.TestCase):
    def test_buggy_vs_fixed_traces_and_token_reduction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = RewindStore(str(Path(tmp) / "demo.db"))

            buggy_tracer = AgentSentryTracer(dsn="")
            buggy = run_buggy_agent(store=store, tracer=buggy_tracer)
            self.assertEqual(buggy["status"], "failed")
            self.assertEqual(buggy["summary"]["failed_tool_calls"], 4)
            self.assertEqual(buggy["summary"]["llm_calls"], 5)

            ops = {s.op for s in buggy_tracer.spans}
            self.assertEqual(ops, {"gen_ai.invoke_agent", "gen_ai.chat", "gen_ai.execute_tool"})

            fixed_tracer = AgentSentryTracer(dsn="")
            fixed = run_fixed_agent(store=store, tracer=fixed_tracer)
            self.assertEqual(fixed["status"], "success")
            self.assertEqual(fixed["summary"]["failed_tool_calls"], 0)
            self.assertEqual(fixed["summary"]["llm_calls"], 2)

            # Verify >70% token savings after fixing the broken tool call loop
            reduction = 1.0 - (fixed["summary"]["total_tokens"] / buggy["summary"]["total_tokens"])
            self.assertGreater(reduction, 0.70)


if __name__ == "__main__":
    unittest.main()
