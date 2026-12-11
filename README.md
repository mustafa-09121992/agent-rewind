# agent-rewind

**Deterministic Time-Travel Debugger for Agentic AI Workflows** — backed by local **SQLite (WAL mode)**, OpenTelemetry-compatible trace/span IDs, and an interactive **Fork-and-Replay Web Inspector**.

Stop burning API tokens re-running steps 1–13 just to debug a tool failure at step 14. `agent-rewind` intercepts every LLM prompt/response, tool call, and state mutation so you can rewind to any step, mock a tool output or patch state, and replay forward deterministically with **zero redundant prior LLM calls**.

## Features
- **Zero-Redundancy Replay** — Steps `1 .. fork_step - 1` replay in O(1) from SQLite without invoking the underlying LLM or external API.
- **Git-Like Fork Lineage** — Every rewind creates an immutable child run linked to `(parent_run_id, fork_step)` so you can compare branches side-by-side.
- **SQLite WAL Mode** — Concurrent reads from the Web Inspector while agents write live traces, with zero external dependencies.
- **OpenTelemetry-Ready Spans** — Every run gets a 32-hex `trace_id`, every step gets a 16-hex `span_id`, and every input is SHA-256 hashed (`input_hash`).
- **Interactive Time-Travel Inspector** — Browse runs, scrub timelines, edit mocked JSON payloads, and fork directly from your browser.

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
python3 -m agent_rewind serve --port 8098
```

### 2. Wrap Any Python Agent Loop
```python
from agent_rewind import RewindEngine, RewindStore

store = RewindStore("traces.db")
engine = RewindEngine(store)

def my_agent(ctx):
    plan = ctx.llm_call("planner", "Build plan", lambda: {"action": "deploy"})
    ctx.mutate_state("save_plan", {"plan": plan})
    res = ctx.tool_call("deploy_tool", plan, lambda: {"ok": False})
    if not res["ok"]:
        raise RuntimeError("deploy failed")
    return ctx.llm_call("summary", res, lambda: "Deployed!")

failed_run = engine.run("deploy-agent", my_agent)

# Rewind to step 3, mock deploy_tool -> {"ok": True}, replay forward (planner LLM is NOT called again!)
fixed_run = engine.fork_and_replay(
    failed_run.run_id,
    my_agent,
    fork_step=3,
    mock_output={"ok": True},
    has_mock_output=True,
)
```

### 3. Benchmark Throughput & Run Tests
```bash
python3 -m agent_rewind bench --steps 500
python3 -m unittest discover -s tests -v
```

See [`ARCHITECTURE.md`](ARCHITECTURE.md) for state-machine design, SQLite WAL schema, and fork semantics.

## License
MIT
