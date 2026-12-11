"""Deterministic recording, rewinding, mocking, and fork-and-replay engine."""

from __future__ import annotations

import copy
import time
from typing import Any, Callable

from .store import RewindStore, RunRecord, StepRecord


class RewindContext:
    """Execution context passed into an agent workflow for recording or deterministic replay."""

    def __init__(
        self,
        store: RewindStore,
        run_id: str,
        *,
        initial_state: dict[str, Any] | None = None,
        replay_steps: dict[int, StepRecord] | None = None,
        fork_step: int | None = None,
        mock_output: Any = None,
        has_mock_output: bool = False,
        state_patch: dict[str, Any] | None = None,
    ):
        self.store = store
        self.run_id = run_id
        self.state: dict[str, Any] = copy.deepcopy(initial_state or {})
        self._replay_steps = replay_steps or {}
        self._fork_step = fork_step
        self._mock_output = mock_output
        self._has_mock_output = has_mock_output
        self._state_patch = state_patch or {}
        self._seq = 0

    def _record_or_replay(
        self,
        kind: str,
        name: str,
        input_data: Any,
        fn: Callable[[], Any],
    ) -> Any:
        self._seq += 1
        seq = self._seq
        t0 = time.monotonic()

        # Case 1: Strictly before fork_step -> deterministic O(1) replay without invoking fn()
        if self._fork_step is not None and seq < self._fork_step and seq in self._replay_steps:
            prior = self._replay_steps[seq]
            self.state = copy.deepcopy(prior.state_after)
            self.store.append_step(
                run_id=self.run_id,
                seq=seq,
                kind=kind,
                name=name,
                input_data=input_data,
                output_data=prior.output_data,
                state_after=copy.deepcopy(self.state),
                status=prior.status,
                error=prior.error,
                replayed=True,
                overridden=False,
                duration_ms=0,
            )
            if prior.status == "error":
                raise RuntimeError(prior.error or f"Replayed error at step {seq}")
            return copy.deepcopy(prior.output_data)

        # Case 2: At fork_step with mocked output or state patch
        if self._fork_step is not None and seq == self._fork_step:
            if self._state_patch:
                self.state.update(copy.deepcopy(self._state_patch))
            if self._has_mock_output:
                out = copy.deepcopy(self._mock_output)
                self.store.append_step(
                    run_id=self.run_id,
                    seq=seq,
                    kind=kind,
                    name=name,
                    input_data=input_data,
                    output_data=out,
                    state_after=copy.deepcopy(self.state),
                    status="ok",
                    replayed=False,
                    overridden=True,
                    duration_ms=0,
                )
                return out

        # Case 3: Live execution
        try:
            out = fn()
            dur = int((time.monotonic() - t0) * 1000)
            self.store.append_step(
                run_id=self.run_id,
                seq=seq,
                kind=kind,
                name=name,
                input_data=input_data,
                output_data=out,
                state_after=copy.deepcopy(self.state),
                status="ok",
                replayed=False,
                overridden=bool(self._fork_step == seq and self._state_patch),
                duration_ms=dur,
            )
            return out
        except Exception as exc:
            dur = int((time.monotonic() - t0) * 1000)
            self.store.append_step(
                run_id=self.run_id,
                seq=seq,
                kind=kind,
                name=name,
                input_data=input_data,
                output_data=None,
                state_after=copy.deepcopy(self.state),
                status="error",
                error=str(exc),
                replayed=False,
                overridden=False,
                duration_ms=dur,
            )
            raise

    def llm_call(self, name: str, prompt: Any, fn: Callable[[], Any]) -> Any:
        """Intercept an LLM prompt/response call."""
        return self._record_or_replay("llm", name, {"prompt": prompt}, fn)

    def tool_call(self, name: str, args: dict[str, Any], fn: Callable[[], Any]) -> Any:
        """Intercept a tool invocation."""
        return self._record_or_replay("tool", name, args, fn)

    def mutate_state(self, name: str, patch: dict[str, Any]) -> dict[str, Any]:
        """Record an explicit agent state transition."""
        def _apply() -> dict[str, Any]:
            self.state.update(copy.deepcopy(patch))
            return copy.deepcopy(patch)

        return self._record_or_replay("state", name, patch, _apply)


class RewindEngine:
    """High-level orchestrator for running, rewinding, forking, and diffing agent runs."""

    def __init__(self, store: RewindStore):
        self.store = store

    def run(
        self,
        workflow_name: str,
        workflow_fn: Callable[[RewindContext], Any],
        *,
        initial_state: dict[str, Any] | None = None,
    ) -> RunRecord:
        run_rec = self.store.create_run(workflow_name)
        ctx = RewindContext(self.store, run_rec.run_id, initial_state=initial_state)
        try:
            workflow_fn(ctx)
            self.store.finish_run(run_rec.run_id, "success")
        except Exception as exc:
            self.store.finish_run(run_rec.run_id, "failed", str(exc))
        return self.store.get_run(run_rec.run_id)

    def fork_and_replay(
        self,
        parent_run_id: str,
        workflow_fn: Callable[[RewindContext], Any],
        *,
        fork_step: int,
        mock_output: Any = None,
        has_mock_output: bool = False,
        state_patch: dict[str, Any] | None = None,
        initial_state: dict[str, Any] | None = None,
    ) -> RunRecord:
        """Rewind to `fork_step`, replay steps 1..fork_step-1 from SQLite, and execute forward."""
        parent = self.store.get_run(parent_run_id)
        prior_steps = {s.seq: s for s in self.store.get_steps(parent_run_id)}
        if fork_step < 1 or fork_step > len(prior_steps) + 1:
            raise ValueError(f"fork_step {fork_step} out of range (1..{len(prior_steps) + 1}).")

        child = self.store.create_run(
            parent.workflow_name,
            parent_run_id=parent_run_id,
            fork_step=fork_step,
            trace_id=parent.trace_id,
        )
        ctx = RewindContext(
            self.store,
            child.run_id,
            initial_state=initial_state,
            replay_steps=prior_steps,
            fork_step=fork_step,
            mock_output=mock_output,
            has_mock_output=has_mock_output,
            state_patch=state_patch,
        )
        try:
            workflow_fn(ctx)
            self.store.finish_run(child.run_id, "success")
        except Exception as exc:
            self.store.finish_run(child.run_id, "failed", str(exc))
        return self.store.get_run(child.run_id)

    def diff_runs(self, run_a_id: str, run_b_id: str) -> dict[str, Any]:
        """Compare two runs step-by-step to highlight divergence, overrides, and status changes."""
        steps_a = {s.seq: s for s in self.store.get_steps(run_a_id)}
        steps_b = {s.seq: s for s in self.store.get_steps(run_b_id)}
        all_seqs = sorted(set(steps_a) | set(steps_b))
        diffs: list[dict[str, Any]] = []
        for seq in all_seqs:
            a = steps_a.get(seq)
            b = steps_b.get(seq)
            same = (
                a is not None
                and b is not None
                and a.output_data == b.output_data
                and a.status == b.status
                and a.state_after == b.state_after
            )
            diffs.append(
                {
                    "seq": seq,
                    "name": (b or a).name,
                    "kind": (b or a).kind,
                    "changed": not same,
                    "a_status": a.status if a else None,
                    "b_status": b.status if b else None,
                    "b_replayed": b.replayed if b else False,
                    "b_overridden": b.overridden if b else False,
                    "a_output": a.output_data if a else None,
                    "b_output": b.output_data if b else None,
                }
            )
        return {"run_a": run_a_id, "run_b": run_b_id, "steps": diffs}
