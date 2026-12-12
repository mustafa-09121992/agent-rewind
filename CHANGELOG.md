# Changelog

All notable changes to `agent-rewind` are documented in this file.

## [0.2.0] - 2026-12-11
### Added
- **Drop-In SDK & Tool Adapters (`agent_rewind/adapters.py`)**:
  - `wrap_tool(ctx, name, fn)` and `wrap_llm(ctx, name, fn)` for zero-boilerplate recording and deterministic O(1) replay of existing Python callables.
  - `wrap_openai_client(ctx, client)` duck-typed proxy for OpenAI-compatible `client.chat.completions.create(...)` clients with zero external dependencies.
- **OpenTelemetry OTLP/JSON Trace Export (`agent_rewind/otel.py`)**:
  - `export_run_otlp(store, run_id)` and CLI command `agent-rewind export-otel <run_id> [--out trace.json]` producing OTLP `resourceSpans` JSON compatible with Jaeger, Grafana Tempo, and Honeycomb.
- **Visual README Hero (`assets/demo.svg`)**: Animated terminal SVG demonstrating step-4 failure recovery with 0 redundant LLM calls.
- **PyPI Trusted Publisher CI (`.github/workflows/publish.yml`)**: Automated package build and OIDC PyPI publishing on `v*.*.*` tag pushes.

## [0.1.0] - 2026-12-11
### Added
- Initial release with SQLite WAL append-only store, `RewindContext`/`RewindEngine`, fork lineage, step diffing, interactive Web Time-Travel Inspector, `ARCHITECTURE.md`, and 500-step WAL benchmark.
