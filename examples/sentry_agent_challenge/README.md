# Sentry Agent Tracing Challenge Demo (`agent-rewind` + Sentry AI Agents)

This example pairs **`agent-rewind`** (deterministic time-travel checkpoints + OTLP/JSON export) with **Sentry Agent Tracing** (`gen_ai.invoke_agent`, `gen_ai.chat`, `gen_ai.execute_tool`, `gen_ai.conversation.id`, and token usage attributes) to diagnose and fix a real-world **broken tool-call retry loop**.

## 3-Step Quickstart

### 1. Install `sentry-sdk` (optional — offline mode works with zero deps)

```bash
pip install sentry-sdk
```

### 2. Set your Sentry DSN (from Sentry → Project Settings → Client Keys)

```bash
export SENTRY_DSN="https://<key>@<org>.ingest.sentry.io/<project>"
```

### 3. Run the Before/After Comparison

```bash
python3 examples/sentry_agent_challenge/agent_demo.py --mode compare --simulate-latency
```

This sends two correlated traces under the same `gen_ai.conversation.id` (`conv-billing-0042`) to Sentry:
- **`buggy` run:** `lookup_invoice` rejects `"INV-2026-0042"` and triggers 4 blind LLM retries (`5` LLM calls, `4` failed tool calls, `5,235` total tokens).
- **`fixed` run:** `lookup_invoice` normalizes `"INV-2026-0042" → 42` cleanly (`2` LLM calls, `0` failed tool calls, `980` total tokens — **81.3% token reduction**).

## Run Offline Unit Tests

```bash
python3 -m unittest discover -s examples/sentry_agent_challenge -v
```
