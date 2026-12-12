# agent-rewind

**Deterministic Time-Travel Debugger for Agentic AI Workflows** — backed by local **SQLite (WAL mode)**, drop-in **OpenAI-compatible & tool adapters**, **OpenTelemetry OTLP/JSON export**, and an interactive **Fork-and-Replay Web Inspector**.

![agent-rewind deterministic time-travel demo](assets/demo.svg)

Stop burning API tokens re-running steps 1–13 just to debug a tool failure at step 14. `agent-rewind` intercepts every LLM prompt/response, tool call, and state mutation so you can rewind to any step, mock a tool output or patch state, and replay forward deterministically with **zero redundant prior LLM calls**.

## Features
- **Zero-Redundancy Replay** — Steps `1 .. fork_step - 1` replay in O(1) from SQLite without invoking the underlying LLM or external API.
- **Drop-In SDK & Tool Adapters (v0.2.0)** — Wrap existing `client.chat.completions.create(...)` OpenAI-compatible clients or any Python tool function in 1 line with `wrap_openai_client`, `wrap_llm`, and `wrap_tool`.
- **OpenTelemetry OTLP/JSON Export (v0.2.0)** — Export any run with `agent-rewind export-otel <run_id> --out trace.json` for Jaeger, Grafana Tempo, or Honeycomb.
- **Git-Like Fork Lineage** — Every rewind creates an immutable child run linked to `(parent_run_id, fork_step)` so you can diff branches side-by-side.
- **SQLite WAL Mode & Interactive Web Inspector** — Concurrent reads while agents write live traces, zero external dependencies.

## Installation
```bash
# Single-command install via pipx (or pip)
pipx install .
# Or run directly without installing
python3 -m agent_rewind serve --port 8098
```

## Quickstart

### 1. Run the Interactive Time-Travel Demo & Inspector
```bash
python3 -m agent_rewind demo
python3 -m agent_rewind runs
python3 -m agent_rewind export-otel <run_id> --out trace.json
python3 -m agent_rewind serve --port 8098
```

### 2. Wrap Any Existing OpenAI-Compatible Client or Tool (v0.2.0)
```python
from agent_rewind import RewindEngine, RewindStore, wrap_openai_client, wrap_tool

store = RewindStore("traces.db")
engine = RewindEngine(store)

def my_agent(ctx):
    client = wrap_openai_client(ctx, raw_openai_client)
    fetch_user = wrap_tool(ctx, "fetch_user", raw_fetch_user)

    plan = client.chat.completions.create(model="gpt-4o-mini", messages=[{"role": "user", "content": "Audit user 42"}])
    user = fetch_user(42)
    return {"plan": plan, "user": user}

failed = engine.run("audit-agent", my_agent)

# Rewind to step 2, mock fetch_user -> {"id": 42, "active": True}, replay forward (0 LLM calls repeated!)
fixed = engine.fork_and_replay(
    failed.run_id,
    my_agent,
    fork_step=2,
    mock_output={"id": 42, "active": True},
    has_mock_output=True,
)
```

### 3. Benchmark Throughput & Run Tests
```bash
python3 -m agent_rewind bench --steps 500
python3 -m unittest discover -s tests -v
```

See [`ARCHITECTURE.md`](ARCHITECTURE.md) and [`CHANGELOG.md`](CHANGELOG.md) for design details and release history.

## License
MIT
