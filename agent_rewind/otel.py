"""OpenTelemetry OTLP/JSON trace exporter for agent-rewind runs."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .store import RewindStore


def _iso_to_unix_nano(iso_ts: str) -> int:
    dt = datetime.strptime(iso_ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1_000_000_000)


def _attr(key: str, value: Any) -> dict[str, Any]:
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    return {"key": key, "value": {"stringValue": str(value)}}


def export_run_otlp(store: RewindStore, run_id: str, *, service_name: str = "agent-rewind") -> dict[str, Any]:
    """Export a recorded run and its steps as an OTLP/JSON `resourceSpans` document."""
    run = store.get_run(run_id)
    steps = store.get_steps(run_id)
    root_span_id = run.trace_id[:16]
    run_start_ns = _iso_to_unix_nano(run.created_at)
    total_ms = sum(max(0, s.duration_ms) for s in steps)
    run_end_ns = run_start_ns + max(1, total_ms) * 1_000_000

    spans: list[dict[str, Any]] = [
        {
            "traceId": run.trace_id,
            "spanId": root_span_id,
            "name": f"workflow:{run.workflow_name}",
            "kind": 1,
            "startTimeUnixNano": str(run_start_ns),
            "endTimeUnixNano": str(run_end_ns),
            "attributes": [
                _attr("agent.run_id", run.run_id),
                _attr("agent.workflow_name", run.workflow_name),
                _attr("agent.status", run.status),
                _attr("agent.step_count", len(steps)),
                *([_attr("agent.parent_run_id", run.parent_run_id)] if run.parent_run_id else []),
                *([_attr("agent.fork_step", run.fork_step)] if run.fork_step is not None else []),
            ],
            "status": {"code": 1 if run.status == "success" else 2, "message": run.error},
        }
    ]

    cursor_ns = run_start_ns
    for s in steps:
        start_ns = cursor_ns
        end_ns = start_ns + max(1, s.duration_ms) * 1_000_000
        cursor_ns = end_ns
        spans.append(
            {
                "traceId": run.trace_id,
                "spanId": s.span_id,
                "parentSpanId": root_span_id,
                "name": f"{s.kind}:{s.name}",
                "kind": 3 if s.kind in ("llm", "tool") else 1,
                "startTimeUnixNano": str(start_ns),
                "endTimeUnixNano": str(end_ns),
                "attributes": [
                    _attr("agent.step.seq", s.seq),
                    _attr("agent.step.kind", s.kind),
                    _attr("agent.step.name", s.name),
                    _attr("agent.step.replayed", s.replayed),
                    _attr("agent.step.overridden", s.overridden),
                    _attr("agent.step.input_hash", s.input_hash),
                ],
                "status": {"code": 1 if s.status == "ok" else 2, "message": s.error},
            }
        )

    return {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        _attr("service.name", service_name),
                        _attr("telemetry.sdk.name", "agent-rewind"),
                        _attr("telemetry.sdk.version", "0.2.0"),
                    ]
                },
                "scopeSpans": [
                    {
                        "scope": {"name": "agent_rewind.otel", "version": "0.2.0"},
                        "spans": spans,
                    }
                ],
            }
        ]
    }
