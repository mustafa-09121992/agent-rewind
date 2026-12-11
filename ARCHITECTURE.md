# Architecture — `agent-rewind`

## Problem Statement
Multi-step AI agent loops are expensive and non-deterministic. When step 14 of a 15-step workflow fails because of a malformed tool payload or a subtle prompt bug, re-executing steps 1–13 wastes latency, API tokens, and often diverges into a completely different failure path.

`agent-rewind` treats an agent execution as an **immutable, event-sourced state machine** stored in local **SQLite (WAL mode)** so you can rewind to any step, patch state or mock a single tool/LLM response, and fork forward deterministically.

## Data Flow

```text
Agent Loop (Python)
   │
   ├─ ctx.llm_call(name, prompt, fn)   ──┐
   ├─ ctx.tool_call(name, args, fn)    ──┼─▶ RewindRecorder
   └─ ctx.mutate_state(patch)          ──┘       │
                                                 ├─ Live mode: executes fn(), records input/output/state snapshot
                                                 └─ Replay mode (step <= fork_step): returns recorded output in O(1),
                                                    0 external LLM/tool calls; applies override at fork_step;
                                                    switches to live execution for step > fork_step.
                                                 │
                                                 ▼
                                      SQLite (PRAGMA journal_mode=WAL)
                                        ├── runs  (run_id, parent_run_id, fork_step, trace_id, status)
                                        └── steps (run_id, seq, span_id, kind, name, input_json, output_json,
                                                   state_after_json, input_hash, replayed, duration_ms)
```

## Key Design Decisions

1. **SQLite WAL Mode + Zero External Dependencies**
   - `PRAGMA journal_mode=WAL` allows the Web Inspector (`agent-rewind serve`) to read live traces concurrently while an agent process is actively writing steps, with zero lock contention and single-file portability.
2. **Fork-on-Rewind Lineage (Git-like Branching)**
   - Rewinding never mutates the original run. Instead, `RewindEngine.fork_and_replay()` creates a child `run_id` linked via `(parent_run_id, fork_step)`.
   - Steps `1 .. fork_step - 1` are copied as `replayed=1` without invoking the underlying LLM/tool callable.
   - At `fork_step`, the debugger optionally injects a **mocked tool/LLM output** or **state patch**, then resumes real execution for `fork_step + 1 .. N`.
3. **OpenTelemetry-Compatible Trace & Span IDs**
   - Every run receives a 32-hex-char `trace_id` and every step receives a 16-hex-char `span_id`, making export to OTel collectors or Jaeger trivial.
4. **Canonical Input Hashing**
   - Inputs are serialized with `json.dumps(..., sort_keys=True)` and SHA-256 hashed (`input_hash`) so drift between original and replayed calls is immediately visible.
