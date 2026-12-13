---
title: "Catching an 81% Token-Burning Tool Loop with Sentry Agent Tracing + agent-rewind"
published: false
tags: sentrychallenge, ai, python, observability
---

*This is a submission for the [Sentry Agent Tracing Challenge](https://dev.to/devteam/join-the-sentry-agent-tracing-challenge-3000-in-prizes-across-three-winners-45a4).*

## What I Built

AI agents rarely fail loudly on step one. More often, a single mismatched tool argument causes a **silent retry spiral** that burns thousands of tokens and multiplies latency before the run finally aborts.

To show how **Sentry Agent Tracing** catches this immediately, I instrumented my open-source deterministic time-travel debugger [**`agent-rewind`**](https://github.com/mustafa-09121992/agent-rewind) with Sentry's AI Agents semantic spans (`gen_ai.invoke_agent`, `gen_ai.chat`, `gen_ai.execute_tool`, and `gen_ai.conversation.id`) on a multi-step **Billing Triage Agent**.

- **GitHub Repository & Runnable Demo:** https://github.com/mustafa-09121992/agent-rewind/tree/main/examples/sentry_agent_challenge
- **Core Stack:** Python 3.13, `sentry-sdk` (`3.1.0` OTel-native spans), SQLite WAL checkpoints (`agent-rewind`), and OpenTelemetry OTLP/JSON export.

---

## How the Agent Is Set Up

The **Billing Triage Agent** processes duplicate-charge refund tickets in three stages:
1. **`extract_ticket_entities` (`gen_ai.chat`):** Extracts the invoice identifier from the ticket (`"Double charge on INV-2026-0042"`).
2. **`lookup_invoice` (`gen_ai.execute_tool`):** Queries the billing store for the invoice record.
3. **`draft_refund_resolution` (`gen_ai.chat`):** Drafts the refund confirmation.

Every step records both `agent-rewind` checkpoints (for deterministic replay) and Sentry AI Agents spans:

```python
with tracer.invoke_agent("billing-triage-agent", conversation_id="conv-billing-0042", mode="buggy"):
    with tracer.llm_chat("extract_ticket_entities", prompt=..., input_tokens=420, output_tokens=95):
        extracted = ctx.llm_call(...)

    with tracer.execute_tool("lookup_invoice", {"invoice_id": raw_id}) as t_span:
        result = ctx.tool_call("lookup_invoice", {"invoice_id": raw_id}, lambda: lookup_invoice_buggy(raw_id))
        t_span.data["gen_ai.tool.output"] = json.dumps(result)
```

---

## What Went Wrong (What Sentry Agent Activity Revealed)

Running `--mode buggy` (`Trace ID: 8c89fa437a86423ea585edd0986c469f`) aborted with a `RuntimeError`, and opening **Sentry Agent Activity** made the entire failure chain unmistakable:

![Sentry Agent Activity — Buggy Run (286.27ms, 10 Spans, 1 Issue, 4 Failed Tool Calls)](https://raw.githubusercontent.com/mustafa-09121992/agent-rewind/main/examples/sentry_agent_challenge/assets/sentry-buggy-trace.png)

1. **4 Consecutive Broken Tool Calls (`gen_ai.execute_tool lookup_invoice`):**
   The planner extracted `"INV-2026-0042"` as a formatted string, while `lookup_invoice_buggy()` expected a raw integer (`42`). Instead of normalizing or failing fast, it returned a soft error dict (`{"ok": false, "error": "invalid invoice_id='INV-2026-0042'; expected integer"}`).
2. **Escalating Token Spiral (`gen_ai.chat`):**
   You can literally watch the token count climb on every retry in Sentry's Timeline: **`515` → `910` → `1K` → `1.2K` → `1.4K`** tokens!
   - **Root Duration:** `286.27 ms`
   - **Spans / Issues:** `10` spans, `1` unhandled Issue (`RuntimeError`)
   - **LLM Calls:** `5` (`4` were pure retry overhead)
   - **Failed Tool Calls:** `4`
   - **Total Tokens:** `5,235` (`4,700` input / `535` output)

---

## How I Fixed It

With the exact failing tool inputs (`attempt: 1..4, invoice_id: "INV-2026-0042"`) surfaced in Sentry's Agent Activity timeline:

1. **Normalized Tool Input Deterministically (`lookup_invoice_fixed`):**
   ```python
   def lookup_invoice_fixed(invoice_id: Any) -> dict[str, Any]:
       if isinstance(invoice_id, str):
           digits = re.findall(r"\d+", invoice_id)
           if digits:
               invoice_id = int(digits[-1])
       if not isinstance(invoice_id, int):
           raise ValueError(f"Unparseable invoice_id: {invoice_id!r}")
       ...
   ```
2. **Fail-Fast Validation + Local `agent-rewind` Verification:**
   Replaced silent soft-error dicts with explicit exceptions and verified the fix via `unittest` before sending the fixed trace (`Trace ID: 26ddc2ed44954c158cb5ae3d7e254f75`) to Sentry:

![Sentry Agent Activity — Fixed Run (83.76ms, 4 Spans, 0 Issues, 0 Failed Tool Calls)](https://raw.githubusercontent.com/mustafa-09121992/agent-rewind/main/examples/sentry_agent_challenge/assets/sentry-fixed-trace.png)

---

## Before vs. After Performance Comparison (Measured in Sentry)

| Metric | Before (`--mode buggy`) | After (`--mode fixed`) | Improvement |
|---|---|---|---|
| Sentry Trace ID | `8c89fa437a86423ea585edd0986c469f` | `26ddc2ed44954c158cb5ae3d7e254f75` | — |
| Agent Outcome | `failed` (`1` Sentry Issue) | **`success` (`0` Sentry Issues)** | Fixed |
| Root Duration | `286.27 ms` | **`83.76 ms`** | **`-70.7%` latency** |
| Total Spans | `10` | **`4`** | **`-60%` spans** |
| LLM Calls (`gen_ai.chat`) | `5` | **`2`** | **`-60%` calls** |
| Failed Tool Calls | `4` | **`0`** | **100% eliminated** |
| **Total Tokens** | **`5,235`** | **`980`** | **`-81.3%` (`4,255` saved)** |
| Estimated Cost (`gpt-4o-mini`) | `$0.001026` | **`$0.000237`** | **`-76.9%` cost** |

---

## Bonus: Broken Tool Calls, Wasted Tokens & Conversation Correlation

Both traces share `gen_ai.conversation.id = "conv-billing-0042"`, tying the broken tool-call retry spiral and the clean fixed run to the same conversation thread while proving how a single tool-contract fix cut **latency by 70.7%** and **token consumption by 81.3%**.

---

## Reproduce Locally in 30 Seconds

```bash
git clone https://github.com/mustafa-09121992/agent-rewind.git
cd agent-rewind
pip install -r examples/sentry_agent_challenge/requirements.txt
export SENTRY_DSN="https://<key>@<org>.ingest.sentry.io/<project>"

# Sends both traces under conv-billing-0042 and prints the before/after summary:
python3 examples/sentry_agent_challenge/agent_demo.py --mode compare --simulate-latency

# Offline verification (zero external dependencies):
python3 -m unittest discover -s examples/sentry_agent_challenge -v
```
