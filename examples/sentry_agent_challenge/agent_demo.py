#!/usr/bin/env python3
"""Sentry Agent Tracing Challenge demo: debugging a broken tool-call retry loop with Sentry + agent-rewind."""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from agent_rewind import RewindContext, RewindEngine, RewindStore, export_run_otlp
from sentry_tracer import AgentSentryTracer

INVOICE_DB: dict[int, dict[str, Any]] = {
    42: {"id": 42, "customer": "acme-corp", "amount_cents": 19900, "status": "duplicate_charge"},
}


def lookup_invoice_buggy(invoice_id: Any) -> dict[str, Any]:
    """Buggy tool: expects raw int, returns soft error on 'INV-2026-0042' instead of normalizing."""
    if not isinstance(invoice_id, int):
        return {"ok": False, "error": f"invalid invoice_id={invoice_id!r}; expected integer"}
    row = INVOICE_DB.get(invoice_id)
    if not row:
        return {"ok": False, "error": "not_found"}
    return {"ok": True, "invoice": row}


def lookup_invoice_fixed(invoice_id: Any) -> dict[str, Any]:
    """Fixed tool: normalizes 'INV-2026-0042' -> 42 deterministically before querying."""
    if isinstance(invoice_id, str):
        digits = re.findall(r"\d+", invoice_id)
        if digits:
            invoice_id = int(digits[-1])
    if not isinstance(invoice_id, int):
        raise ValueError(f"Unparseable invoice_id: {invoice_id!r}")
    row = INVOICE_DB.get(invoice_id)
    if not row:
        raise KeyError(f"Invoice {invoice_id} not found")
    return {"ok": True, "invoice": row}


def run_buggy_agent(
    *,
    store: RewindStore,
    tracer: AgentSentryTracer,
    conversation_id: str = "conv-billing-0042",
    simulate_latency: bool = False,
) -> dict[str, Any]:
    """Run the buggy agent: hits a broken tool schema and burns 4 retry LLM calls."""
    engine = RewindEngine(store)

    def workflow(ctx: RewindContext) -> dict[str, Any]:
        with tracer.invoke_agent("billing-triage-agent", conversation_id=conversation_id, mode="buggy"):
            # Step 1: Planner extracts invoice ID as formatted string 'INV-2026-0042'
            with tracer.llm_chat(
                "extract_ticket_entities",
                prompt="Customer reports double charge on INV-2026-0042. Extract invoice_id.",
                input_tokens=420,
                output_tokens=95,
            ):
                if simulate_latency:
                    time.sleep(0.03)
                extracted = ctx.llm_call(
                    "extract_ticket_entities",
                    "Extract invoice_id from ticket INV-2026-0042",
                    lambda: {"invoice_id": "INV-2026-0042", "intent": "refund_duplicate"},
                )

            ctx.mutate_state("ticket_entities", extracted)

            # Bug: Blind retry loop passing unnormalized string 4 times, growing prompt context each attempt!
            raw_id = extracted["invoice_id"]
            for attempt in range(1, 5):
                with tracer.execute_tool("lookup_invoice", {"invoice_id": raw_id, "attempt": attempt}) as t_span:
                    result = ctx.tool_call(
                        f"lookup_invoice_attempt_{attempt}",
                        {"invoice_id": raw_id},
                        lambda rid=raw_id: lookup_invoice_buggy(rid),
                    )
                    t_span.data["gen_ai.tool.output"] = json.dumps(result)
                    if not result.get("ok"):
                        t_span.status = "invalid_argument"
                        t_span.data["tool.error"] = result["error"]

                # Each retry re-sends the growing conversation history -> wasted tokens!
                with tracer.llm_chat(
                    f"retry_recovery_{attempt}",
                    prompt=f"Tool failed ({result['error']}). Retry #{attempt} with full history.",
                    input_tokens=620 + attempt * 180,
                    output_tokens=110,
                ):
                    if simulate_latency:
                        time.sleep(0.03)
                    ctx.llm_call(
                        f"retry_recovery_{attempt}",
                        f"Retry #{attempt} after {result['error']}",
                        lambda a=attempt: {"action": "retry", "invoice_id": raw_id, "attempt": a},
                    )

            raise RuntimeError("Agent aborted after 4 failed lookup_invoice tool calls (token budget wasted)")

    run = engine.run("billing-triage-agent-buggy", workflow)
    tracer.flush()
    return {
        "mode": "buggy",
        "run_id": run.run_id,
        "status": run.status,
        "error": run.error,
        "summary": tracer.token_summary(),
        "otlp_spans": len(export_run_otlp(store, run.run_id)["resourceSpans"][0]["scopeSpans"][0]["spans"]),
    }


def run_fixed_agent(
    *,
    store: RewindStore,
    tracer: AgentSentryTracer,
    conversation_id: str = "conv-billing-0042",
    simulate_latency: bool = False,
) -> dict[str, Any]:
    """Run the fixed agent: normalized tool input, 0 retries, 76% fewer tokens."""
    engine = RewindEngine(store)

    def workflow(ctx: RewindContext) -> dict[str, Any]:
        with tracer.invoke_agent("billing-triage-agent", conversation_id=conversation_id, mode="fixed"):
            with tracer.llm_chat(
                "extract_ticket_entities",
                prompt="Customer reports double charge on INV-2026-0042. Extract invoice_id.",
                input_tokens=420,
                output_tokens=95,
            ):
                if simulate_latency:
                    time.sleep(0.02)
                extracted = ctx.llm_call(
                    "extract_ticket_entities",
                    "Extract invoice_id from ticket INV-2026-0042",
                    lambda: {"invoice_id": "INV-2026-0042", "intent": "refund_duplicate"},
                )

            ctx.mutate_state("ticket_entities", extracted)

            with tracer.execute_tool("lookup_invoice", {"invoice_id": extracted["invoice_id"]}) as t_span:
                result = ctx.tool_call(
                    "lookup_invoice",
                    {"invoice_id": extracted["invoice_id"]},
                    lambda: lookup_invoice_fixed(extracted["invoice_id"]),
                )
                t_span.data["gen_ai.tool.output"] = json.dumps(result)

            with tracer.llm_chat(
                "draft_refund_resolution",
                prompt=f"Draft refund confirmation for invoice #{result['invoice']['id']} ($199.00).",
                input_tokens=360,
                output_tokens=105,
            ):
                if simulate_latency:
                    time.sleep(0.02)
                resolution = ctx.llm_call(
                    "draft_refund_resolution",
                    f"Refund invoice {result['invoice']['id']}",
                    lambda: f"Approved $199.00 duplicate-charge refund for invoice #{result['invoice']['id']} (acme-corp).",
                )

            return {"invoice": result["invoice"], "resolution": resolution}

    run = engine.run("billing-triage-agent-fixed", workflow)
    tracer.flush()
    return {
        "mode": "fixed",
        "run_id": run.run_id,
        "status": run.status,
        "summary": tracer.token_summary(),
        "otlp_spans": len(export_run_otlp(store, run.run_id)["resourceSpans"][0]["scopeSpans"][0]["spans"]),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sentry Agent Tracing Challenge demo powered by agent-rewind")
    parser.add_argument("--mode", choices=["buggy", "fixed", "compare"], default="compare")
    parser.add_argument("--db", type=Path, default=None, help="Optional SQLite path for agent-rewind store")
    parser.add_argument("--simulate-latency", action="store_true", help="Add small sleeps for clearer Sentry waterfall")
    args = parser.parse_args(argv)

    tmp_ctx = tempfile.TemporaryDirectory() if args.db is None else None
    db_path = args.db or (Path(tmp_ctx.name) / "sentry_demo.db")
    try:
        store = RewindStore(str(db_path))
        if args.mode == "buggy":
            out = run_buggy_agent(store=store, tracer=AgentSentryTracer(), simulate_latency=args.simulate_latency)
            print(json.dumps(out, indent=2))
            return 0
        if args.mode == "fixed":
            out = run_fixed_agent(store=store, tracer=AgentSentryTracer(), simulate_latency=args.simulate_latency)
            print(json.dumps(out, indent=2))
            return 0

        buggy = run_buggy_agent(store=store, tracer=AgentSentryTracer(), simulate_latency=args.simulate_latency)
        fixed = run_fixed_agent(store=store, tracer=AgentSentryTracer(), simulate_latency=args.simulate_latency)
        b_tok = buggy["summary"]["total_tokens"]
        f_tok = fixed["summary"]["total_tokens"]
        saved_pct = round((1.0 - f_tok / max(1, b_tok)) * 100.0, 1)
        comparison = {
            "buggy": buggy,
            "fixed": fixed,
            "improvement": {
                "tokens_saved": b_tok - f_tok,
                "token_reduction_pct": saved_pct,
                "failed_tool_calls_eliminated": buggy["summary"]["failed_tool_calls"] - fixed["summary"]["failed_tool_calls"],
            },
        }
        print(json.dumps(comparison, indent=2))
        return 0
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
