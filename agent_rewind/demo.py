"""Built-in realistic 6-step autonomous release agent demo for time-travel debugging."""

from __future__ import annotations

from typing import Any

from .engine import RewindContext, RewindEngine
from .store import RewindStore


def release_agent_workflow(ctx: RewindContext) -> dict[str, Any]:
    """A 6-step agent loop that fails at step 4 unless mocked/patched via time-travel."""
    plan = ctx.llm_call(
        "planner_llm",
        "Draft release checklist for payment-service v2.4.0",
        lambda: {"steps": ["run_tests", "check_migrations", "deploy_canary"], "risk": "medium"},
    )
    ctx.mutate_state("store_plan", {"plan": plan, "service": "payment-service", "version": "2.4.0"})

    tests = ctx.tool_call(
        "pytest_runner",
        {"suite": "unit+integration"},
        lambda: {"passed": 142, "failed": 0, "coverage": 91.4},
    )

    # Step 4: Flaky / failing external migration check tool!
    migration = ctx.tool_call(
        "schema_diff_tool",
        {"env": "staging", "version": ctx.state["version"]},
        lambda: {"compatible": False, "breaking_column": "invoices.tax_rate_cents"},
    )

    if not migration.get("compatible"):
        raise RuntimeError(
            f"Canary blocked: incompatible schema column '{migration.get('breaking_column', 'unknown')}'"
        )

    canary = ctx.tool_call(
        "deploy_canary",
        {"service": ctx.state["service"], "traffic_pct": 10},
        lambda: {"deployment_id": "dep-8841", "status": "healthy", "p99_ms": 41},
    )

    summary = ctx.llm_call(
        "release_summarizer_llm",
        f"Summarize deployment {canary['deployment_id']} with {tests['passed']} tests passed",
        lambda: f"Released {ctx.state['service']} v{ctx.state['version']} ({canary['deployment_id']}, p99=41ms).",
    )
    return {"summary": summary, "canary": canary}


def seed_demo_runs(store: RewindStore) -> dict[str, str]:
    """Create a failing initial run + a time-travel forked recovery run."""
    engine = RewindEngine(store)
    original = engine.run("release-agent", release_agent_workflow)
    forked = engine.fork_and_replay(
        original.run_id,
        release_agent_workflow,
        fork_step=4,
        mock_output={"compatible": True, "breaking_column": None, "note": "Mocked safe migration"},
        has_mock_output=True,
    )
    return {"original_run_id": original.run_id, "forked_run_id": forked.run_id}
