---
title: "Catching an 81% Token-Burning Tool Loop with Sentry Agent Tracing + agent-rewind"
published: false
tags: sentrychallenge, ai, python, observability
---

*This is a submission for the [Sentry Agent Tracing Challenge](https://dev.to/devteam/join-the-sentry-agent-tracing-challenge-3000-in-prizes-across-three-winners-45a4).*

## What I Built

I instrumented my open-source Python time-travel agent debugger [**`agent-rewind`**](https://github.com/mustafa-09121992/agent-rewind) with **Sentry Agent Tracing** (`gen_ai.invoke_agent`, `gen_ai.chat`, `gen_ai.execute_tool`, and `gen_ai.conversation.id`) on a multi-step **Billing Triage Agent**.

- **Repository & Runnable Demo:** https://github.com/mustafa-09121992/agent-rewind/tree/main/examples/sentry_agent_challenge
- **Key Idea:** Use Sentry Agent Tracing to spot *which* tool call broke and *how many tokens* the retry loop burned, then use `agent-rewind` checkpoints to replay and verify the fix deterministically.

## How the Agent Performs (Before the Fix)

In `--mode buggy`, the agent parses a customer ticket (`"Double charge on INV-2026-0042"`) and calls `lookup_invoice`.

<!-- TODO: Insert Screenshot #1 — Sentry AI Agents Trace Waterfall for the buggy run -->
![Sentry Trace — Buggy Run Waterfall](REPLACE_WITH_SENTRY_BUGGY_SCREENSHOT_URL)

### What Sentry Traces Revealed
1. **Broken Tool Call (`gen_ai.execute_tool lookup_invoice`):** The planner extracted `"INV-2026-0042"` (string), but `lookup_invoice` expected an `int` (`42`). Instead of failing fast, it returned a soft error dict `{"ok": false, "error": "invalid invoice_id='INV-2026-0042'; expected integer"}`.
2. **Wasted Token Spiral (`gen_ai.chat`):** Each failed tool call triggered another LLM recovery step with an expanding conversation history:
   - **LLM Calls:** `5` (4 were pure retry overhead)
   - **Failed Tool Calls:** `4`
   - **Total Tokens:** `5,235` (`4,700` input / `535` output)
   - **Outcome:** Aborted with `RuntimeError` after exhausting retries.

## How I Fixed It

Using the exact `gen_ai.tool.input` and `gen_ai.tool.output` payloads surfaced in Sentry:
1. Added deterministic input normalization in `lookup_invoice_fixed()` (`"INV-2026-0042" → 42`) and raised explicit schema errors instead of silent soft-error dicts.
2. Verified the recovery locally via `agent-rewind` checkpoints + `unittest` before re-running against Sentry.

<!-- TODO: Insert Screenshot #2 — Sentry AI Agents Trace Waterfall for the fixed run -->
![Sentry Trace — Fixed Run Waterfall](REPLACE_WITH_SENTRY_FIXED_SCREENSHOT_URL)

## Before vs. After Metrics

| Metric | Before (`--mode buggy`) | After (`--mode fixed`) | Improvement |
|---|---|---|---|
| Agent Outcome | `failed` (`RuntimeError`) | **`success`** | Fixed |
| LLM Calls (`gen_ai.chat`) | `5` | **`2`** | `-60%` calls |
| Failed Tool Calls | `4` | **`0`** | **100% eliminated** |
| Total Tokens | `5,235` | **`980`** | **`-81.3%` tokens** |
| Estimated Cost (`gpt-4o-mini`) | `$0.001026` | **`$0.000237`** | **`-76.9%` cost** |

## Bonus: Conversations & Broken Tool Calls

Both runs are tagged with `gen_ai.conversation.id = "conv-billing-0042"`, making it easy to compare the failing conversation trace and the fixed conversation trace side-by-side inside Sentry's AI Agents view.

<!-- TODO: Insert Screenshot #3 — Sentry Conversations / Token Usage comparison -->
![Sentry Conversations View](REPLACE_WITH_SENTRY_CONVERSATIONS_SCREENSHOT_URL)

## Reproduce Locally in 30 Seconds

```bash
git clone https://github.com/mustafa-09121992/agent-rewind.git
cd agent-rewind
pip install sentry-sdk
export SENTRY_DSN="your-sentry-dsn"
python3 examples/sentry_agent_challenge/agent_demo.py --mode compare --simulate-latency
```
