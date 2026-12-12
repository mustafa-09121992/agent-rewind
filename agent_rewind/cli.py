"""Command-line interface for agent-rewind."""

from __future__ import annotations

import argparse
import json
import tempfile
import time
from pathlib import Path

from .demo import release_agent_workflow, seed_demo_runs
from .engine import RewindEngine
from .otel import export_run_otlp
from .server import create_server
from .store import RewindStore


def cmd_demo(args: argparse.Namespace) -> int:
    store = RewindStore(args.db)
    ids = seed_demo_runs(store)
    print(f"Seeded demo runs in {args.db}:")
    print(f"  Original (failed at step 4): {ids['original_run_id']}")
    print(f"  Forked   (replayed 1-3, mocked step 4, succeeded): {ids['forked_run_id']}")
    return 0


def cmd_runs(args: argparse.Namespace) -> int:
    store = RewindStore(args.db)
    runs = store.list_runs()
    if args.json:
        print(json.dumps([r.to_dict() for r in runs], indent=2))
        return 0
    if not runs:
        print("No runs recorded yet. Run `agent-rewind demo` to seed a trace.")
        return 0
    for r in runs:
        lineage = f" (fork of {r.parent_run_id}@step{r.fork_step})" if r.parent_run_id else ""
        print(f"- {r.run_id} | {r.workflow_name} | {r.status.upper():<7} | {r.step_count} steps{lineage}")
    return 0


def cmd_inspect(args: argparse.Namespace) -> int:
    store = RewindStore(args.db)
    run = store.get_run(args.run_id)
    steps = store.get_steps(args.run_id)
    if args.json:
        print(json.dumps({"run": run.to_dict(), "steps": [s.to_dict() for s in steps]}, indent=2))
        return 0
    print(f"\n=== Run {run.run_id} ({run.workflow_name}) [{run.status.upper()}] trace={run.trace_id[:12]} ===")
    for s in steps:
        flags = []
        if s.replayed:
            flags.append("REPLAYED")
        if s.overridden:
            flags.append("OVERRIDDEN")
        flag_str = f" [{' '.join(flags)}]" if flags else ""
        print(f"  #{s.seq} [{s.kind.upper():<5}] {s.name:<24} {s.status.upper():<5} ({s.duration_ms}ms){flag_str}")
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    store = RewindStore(args.db)
    engine = RewindEngine(store)
    res = engine.diff_runs(args.run_a, args.run_b)
    if args.json:
        print(json.dumps(res, indent=2))
        return 0
    print(f"Diff {args.run_a} -> {args.run_b}:")
    for s in res["steps"]:
        mark = "DIFF" if s["changed"] else "SAME"
        print(f"  #{s['seq']} [{mark}] {s['name']:<24} ({s['a_status']} -> {s['b_status']})")
    return 0


def cmd_bench(args: argparse.Namespace) -> int:
    with tempfile.TemporaryDirectory() as tmp:
        store = RewindStore(Path(tmp) / "bench.db")
        engine = RewindEngine(store)
        steps_n = args.steps

        def _bench_wf(ctx):
            for i in range(steps_n):
                ctx.tool_call(f"tool_{i % 5}", {"i": i}, lambda i=i: {"ok": True, "i": i})

        t0 = time.perf_counter()
        orig = engine.run("bench", _bench_wf)
        rec_s = time.perf_counter() - t0

        t1 = time.perf_counter()
        engine.fork_and_replay(orig.run_id, _bench_wf, fork_step=steps_n, mock_output={"ok": True}, has_mock_output=True)
        rep_s = time.perf_counter() - t1

        print(f"Benchmark ({steps_n} steps, SQLite WAL):")
        print(f"  Record throughput : {steps_n / max(rec_s, 1e-6):,.0f} steps/sec ({rec_s * 1000:.1f}ms)")
        print(f"  Replay throughput : {steps_n / max(rep_s, 1e-6):,.0f} steps/sec ({rep_s * 1000:.1f}ms)")
    return 0


def cmd_export_otel(args: argparse.Namespace) -> int:
    store = RewindStore(args.db)
    payload = export_run_otlp(store, args.run_id, service_name=args.service_name)
    text = json.dumps(payload, indent=2)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
        print(f"Exported OTLP trace for run '{args.run_id}' -> {args.out}")
    else:
        print(text)
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    store = RewindStore(args.db)
    if not store.list_runs():
        seed_demo_runs(store)
    server = create_server(store, workflow_fn=release_agent_workflow, host=args.host, port=args.port)
    print(f"agent-rewind Time-Travel Inspector running at http://{args.host}:{args.port} (db: {args.db})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-rewind",
        description="Deterministic time-travel debugger for agentic AI workflows.",
    )
    parser.add_argument("--db", default="agent_rewind.db", help="SQLite WAL database path (default: agent_rewind.db)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="Run the 6-step release agent demo + time-travel recovery fork")
    p_demo.set_defaults(func=cmd_demo)

    p_runs = sub.add_parser("runs", help="List recorded runs and forks")
    p_runs.add_argument("--json", action="store_true")
    p_runs.set_defaults(func=cmd_runs)

    p_ins = sub.add_parser("inspect", help="Inspect all steps of a run")
    p_ins.add_argument("run_id")
    p_ins.add_argument("--json", action="store_true")
    p_ins.set_defaults(func=cmd_inspect)

    p_diff = sub.add_parser("diff", help="Diff two runs step-by-step")
    p_diff.add_argument("run_a")
    p_diff.add_argument("run_b")
    p_diff.add_argument("--json", action="store_true")
    p_diff.set_defaults(func=cmd_diff)

    p_bench = sub.add_parser("bench", help="Benchmark SQLite WAL recording & deterministic replay throughput")
    p_bench.add_argument("--steps", type=int, default=500)
    p_bench.set_defaults(func=cmd_bench)

    p_otel = sub.add_parser("export-otel", help="Export a run as an OpenTelemetry OTLP/JSON trace")
    p_otel.add_argument("run_id")
    p_otel.add_argument("--out", default="", help="Optional output file path (prints JSON to stdout if omitted)")
    p_otel.add_argument("--service-name", default="agent-rewind")
    p_otel.set_defaults(func=cmd_export_otel)

    p_serve = sub.add_parser("serve", help="Launch the Time-Travel Web Inspector")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8098)
    p_serve.set_defaults(func=cmd_serve)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
