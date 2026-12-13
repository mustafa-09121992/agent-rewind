"""Sentry Agent Tracing instrumentation helper with offline span capture fallback.

Follows Sentry's AI Agents / OpenTelemetry GenAI semantic conventions:
  - gen_ai.invoke_agent
  - gen_ai.chat
  - gen_ai.execute_tool
  - gen_ai.conversation.id, gen_ai.request.model, gen_ai.usage.*
"""

from __future__ import annotations

import contextlib
import json
import os
import time
from dataclasses import dataclass, field
from typing import Any, Iterator

try:
    import sentry_sdk  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - optional dependency for live Sentry export
    sentry_sdk = None


@dataclass
class RecordedSpan:
    op: str
    description: str
    data: dict[str, Any] = field(default_factory=dict)
    status: str = "ok"
    duration_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.op,
            "description": self.description,
            "status": self.status,
            "duration_ms": round(self.duration_ms, 2),
            "data": dict(self.data),
        }


class AgentSentryTracer:
    """Dual-mode tracer: sends real spans to Sentry when SENTRY_DSN is set, and always records locally."""

    def __init__(
        self,
        *,
        dsn: str | None = None,
        environment: str = "sentry-challenge-demo",
        model: str = "gpt-4o-mini",
    ) -> None:
        self.dsn = dsn if dsn is not None else os.environ.get("SENTRY_DSN", "").strip()
        self.environment = environment
        self.model = model
        self.live_sentry = False
        self.spans: list[RecordedSpan] = []

        if self.dsn and sentry_sdk is not None:
            sentry_sdk.init(
                dsn=self.dsn,
                environment=self.environment,
                traces_sample_rate=1.0,
            )
            self.live_sentry = True

    @contextlib.contextmanager
    def invoke_agent(self, agent_name: str, *, conversation_id: str, mode: str) -> Iterator[RecordedSpan]:
        attrs = {
            "gen_ai.operation.name": "invoke_agent",
            "gen_ai.agent.name": agent_name,
            "gen_ai.conversation.id": conversation_id,
            "agent_rewind.mode": mode,
        }
        with self._span("gen_ai.invoke_agent", f"invoke_agent {agent_name}", attrs) as rec:
            yield rec

    @contextlib.contextmanager
    def llm_chat(
        self,
        step_name: str,
        *,
        prompt: str,
        input_tokens: int,
        output_tokens: int,
    ) -> Iterator[RecordedSpan]:
        attrs = {
            "gen_ai.operation.name": "chat",
            "gen_ai.system": "openai",
            "gen_ai.request.model": self.model,
            "gen_ai.usage.input_tokens": input_tokens,
            "gen_ai.usage.output_tokens": output_tokens,
            "gen_ai.usage.total_tokens": input_tokens + output_tokens,
            "gen_ai.prompt.preview": prompt[:160],
        }
        with self._span("gen_ai.chat", f"chat {self.model} ({step_name})", attrs) as rec:
            yield rec

    @contextlib.contextmanager
    def execute_tool(self, tool_name: str, tool_input: dict[str, Any]) -> Iterator[RecordedSpan]:
        attrs = {
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": tool_name,
            "gen_ai.tool.input": json.dumps(tool_input, sort_keys=True),
        }
        with self._span("gen_ai.execute_tool", f"execute_tool {tool_name}", attrs) as rec:
            yield rec

    @contextlib.contextmanager
    def _span(self, op: str, description: str, attrs: dict[str, Any]) -> Iterator[RecordedSpan]:
        rec = RecordedSpan(op=op, description=description, data=dict(attrs))
        t0 = time.perf_counter()

        if self.live_sentry and sentry_sdk is not None:
            is_root = op == "gen_ai.invoke_agent"
            if is_root and hasattr(sentry_sdk, "new_trace"):
                sentry_sdk.new_trace()

            start_tx = getattr(sentry_sdk, "start_transaction", None)
            is_v3 = start_tx is None
            if is_v3:
                cm = sentry_sdk.start_span(name=description, attributes={"sentry.op": op, **attrs})
            elif is_root:
                cm = start_tx(op=op, name=description)
            else:
                cm = sentry_sdk.start_span(op=op, description=description)

            with cm as s_span:
                if is_root and hasattr(s_span, "trace_id") and s_span.trace_id:
                    rec.data["sentry.trace_id"] = str(s_span.trace_id)
                if not is_v3:
                    for k, v in attrs.items():
                        s_span.set_data(k, v)
                try:
                    yield rec
                except Exception as exc:
                    rec.status = "error"
                    rec.data["error.message"] = str(exc)
                    if is_v3:
                        s_span.status = "error"
                    else:
                        s_span.set_status("internal_error")
                    sentry_sdk.capture_exception(exc)
                    raise
                finally:
                    rec.duration_ms = (time.perf_counter() - t0) * 1000.0
                    if rec.status != "ok":
                        if is_v3:
                            s_span.status = "error"
                        else:
                            s_span.set_status(rec.status)
                    if is_v3:
                        s_span.set_attributes(rec.data)
                    else:
                        for k, v in rec.data.items():
                            s_span.set_data(k, v)
                    self.spans.append(rec)
        else:
            try:
                yield rec
            except Exception as exc:
                rec.status = "internal_error"
                rec.data["error.message"] = str(exc)
                raise
            finally:
                rec.duration_ms = (time.perf_counter() - t0) * 1000.0
                self.spans.append(rec)

    def flush(self) -> None:
        if self.live_sentry and sentry_sdk is not None:
            sentry_sdk.flush(timeout=5.0)

    def token_summary(self) -> dict[str, Any]:
        llm_spans = [s for s in self.spans if s.op == "gen_ai.chat"]
        tool_spans = [s for s in self.spans if s.op == "gen_ai.execute_tool"]
        in_tok = sum(int(s.data.get("gen_ai.usage.input_tokens", 0)) for s in llm_spans)
        out_tok = sum(int(s.data.get("gen_ai.usage.output_tokens", 0)) for s in llm_spans)
        failed_tools = sum(1 for s in tool_spans if s.status != "ok" or s.data.get("tool.error"))
        # Approximate gpt-4o-mini pricing ($0.15 / 1M input, $0.60 / 1M output)
        est_cost_usd = (in_tok * 0.15 + out_tok * 0.60) / 1_000_000.0
        return {
            "llm_calls": len(llm_spans),
            "tool_calls": len(tool_spans),
            "failed_tool_calls": failed_tools,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "total_tokens": in_tok + out_tok,
            "estimated_cost_usd": round(est_cost_usd, 6),
            "live_sentry_exported": self.live_sentry,
            "sentry_trace_ids": [
                s.data["sentry.trace_id"]
                for s in self.spans
                if s.op == "gen_ai.invoke_agent" and "sentry.trace_id" in s.data
            ],
        }
