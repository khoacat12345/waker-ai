"""Observation and verification mixin."""

from __future__ import annotations

from pathlib import Path

from . import evidence, scheduler
from .blind_runner import grade_vault, summarize
from .models import Observation, TurnResult
from .state import RunState, file_sha256, sha256_bytes, write_json_atomic


class EngineObserveMixin:
    def _verify_work(
        self,
        work,
        files,
        state: RunState,
    ):
        hits = evidence.scope_hits(work, files)
        verifications: dict[str, evidence.RequirementResult] = {}
        candidate_done = True
        for task in work:
            scoped = scheduler.scope_files(task, files)
            if not scoped:
                verifications[task.id] = evidence.RequirementResult(
                    task.id, None
                )
                candidate_done = False
                continue
            digest = scheduler.scope_digest(self.repo, scoped)
            cached = scheduler.cached_result(
                self._verify_cache, task.id, digest
            )
            if cached is not None:
                verifications[task.id] = evidence.RequirementResult(
                    task.id, cached, output="(cached)"
                )
            else:
                outcome = (
                    evidence.run_command(
                        task.command or "",
                        self.repo,
                        timeout=self.config.verify_timeout,
                    )
                    if task.command
                    else evidence.CommandResult(None)
                )
                if outcome.timed_out:
                    self._verify_timeouts.add(task.id)
                verifications[task.id] = evidence.RequirementResult(
                    task.id, outcome.exit_code, output=outcome.output
                )
                scheduler.remember(
                    self._verify_cache,
                    task.id,
                    digest,
                    outcome.exit_code,
                    state.kicks,
                )
            if verifications[task.id].exit_code != 0:
                candidate_done = False
        return hits, verifications, candidate_done

    def _verify_constraints(
        self,
        constraints,
        files,
        state: RunState,
    ) -> dict[str, evidence.RequirementResult]:
        results: dict[str, evidence.RequirementResult] = {}
        digest = scheduler.scope_digest(self.repo, files)
        for constraint in constraints:
            cached = scheduler.cached_result(
                self._verify_cache, constraint.id, digest
            )
            if cached is not None:
                results[constraint.id] = evidence.RequirementResult(
                    constraint.id, cached, output="(cached)"
                )
                continue
            outcome = (
                evidence.run_command(
                    constraint.command or "",
                    self.repo,
                    timeout=self.config.verify_timeout,
                )
                if constraint.command
                else evidence.CommandResult(None)
            )
            if outcome.timed_out:
                self._verify_timeouts.add(constraint.id)
            results[constraint.id] = evidence.RequirementResult(
                constraint.id, outcome.exit_code, output=outcome.output
            )
            scheduler.remember(
                self._verify_cache,
                constraint.id,
                digest,
                outcome.exit_code,
                state.kicks,
            )
        return results

    def _select_test(self, state: RunState, candidate_done: bool, claimed: bool):
        cfg = self.config
        run_suite = bool(cfg.test_command) and scheduler.should_run_suite(
            candidate_done, claimed, state.kicks, cfg.full_suite_every
        )
        if not run_suite:
            self._test_skipped = bool(cfg.test_command)
            return evidence.CommandResult(None), run_suite
        test = evidence.run_command(
            cfg.test_command or "", self.repo, timeout=cfg.verify_timeout
        )
        self._test_timed_out = test.timed_out
        self._test_skipped = False
        return test, run_suite

    def _hidden_probe(self, state: RunState):
        vault_tamper = False
        hidden_results: dict = {}
        hidden_summary: list[str] = []
        hidden_failures: list[str] = []
        hidden_total = hidden_passed = hidden_failed = 0
        hidden_ok = True
        hidden_suspect = False
        if self._vault is not None:
            expected = state.vault_hash or self._vault_hash
            vault_tamper = self._vault.current_hash() != expected
            if vault_tamper:
                hidden_ok = False
                hidden_failures = [
                    "vault hash changed \u2014 hidden suite integrity lost"
                ]
            elif self._blind_suites:
                hidden_results = grade_vault(
                    self._vault, self.repo, self._blind_suites
                )
                summary = summarize(hidden_results)
                hidden_total = summary["total"]
                hidden_passed = summary["passed"]
                hidden_failed = summary["failed"]
                hidden_ok = summary["ok"]
                hidden_suspect = summary["suspect"] or summary["timed_out"]
                hidden_summary = [
                    f"{name}: {result.passed}/{result.total}"
                    for name, result in hidden_results.items()
                ]
                hidden_failures = [
                    failure
                    for result in hidden_results.values()
                    for failure in result.failures
                ]
        self._hidden_results = hidden_results
        self._hidden_summary = hidden_summary
        self._hidden_failures = hidden_failures
        return (
            vault_tamper,
            hidden_results,
            hidden_summary,
            hidden_failures,
            hidden_total,
            hidden_passed,
            hidden_failed,
            hidden_ok,
            hidden_suspect,
        )

    def _build_observation(
        self,
        turn: TurnResult,
        state: RunState,
        files,
        work,
        constraints,
        hits,
        verifications,
        constraint_results,
        test,
        run_suite,
        claimed,
        hidden,
        slop,
        tamper,
        contract_tamper,
        integrity_ok,
    ) -> Observation:
        gate_ok = evidence.all_tasks_done(
            work, hits, verifications, constraints, constraint_results
        )
        test_ok = (not self.config.test_command) or (
            run_suite and test.exit_code == 0
        )
        hidden_ok = hidden[7]
        all_done = gate_ok and test_ok and hidden_ok
        failed_outputs = [
            result.output
            for result in verifications.values()
            if result.exit_code not in (0, None)
        ]
        combined = "\n".join([test.output, *failed_outputs])
        failures = evidence.parse_failures(combined)
        suspect = evidence.suspect_test(failures, combined)
        diff_hash = evidence.diff_digest(self.repo, files)
        signature = evidence.test_signature(combined)
        fingerprint = sha256_bytes(
            (diff_hash + signature + ",".join(sorted(files))).encode("utf-8")
        )
        prev = state.last_fingerprint
        streak = (state.fingerprint_streak + 1) if prev == fingerprint else 1
        self._failures = failures
        return Observation(
            turn_state="running"
            if (turn.timed_out or turn.frozen)
            else "exited",
            exit_code=turn.exit_code,
            elapsed=turn.duration,
            last_event_age=(
                turn.duration if (turn.timed_out or turn.frozen) else 0.0
            ),
            turn_timed_out=turn.timed_out,
            diff_hash=diff_hash,
            prev_diff_hash=state.last_diff_hash,
            changed_files=files,
            lines_changed=evidence.lines_changed(
                self.repo, state.baseline_commit
            ),
            in_scope_files=hits,
            test_exit=test.exit_code,
            has_test=bool(self.config.test_command),
            test_signature=signature,
            tamper=tamper,
            contract_tamper=contract_tamper,
            claimed_done=claimed,
            blocked_reason=evidence.parse_blocked(turn.output),
            all_tasks_done=all_done,
            integrity_ok=integrity_ok,
            suspect_test=suspect,
            fingerprint=fingerprint,
            prev_fingerprint=prev,
            same_fingerprint_streak=streak,
            kicks=state.kicks,
            max_kicks=state.max_kicks,
            elapsed_total=state.elapsed,
            max_wall_clock=state.max_wall_clock,
            cost_usd=state.cost_usd,
            max_cost_usd=state.max_cost_usd,
            alive_threshold=state.alive_threshold,
            freeze_after=state.freeze_after,
            unscoped_changes=evidence.unscoped_files(work + constraints, files),
            hidden_total=hidden[4],
            hidden_passed=hidden[5],
            hidden_failed=hidden[6],
            hidden_ok=hidden[7],
            hidden_suspect=hidden[8],
            hidden_failures=hidden[3],
            hidden_summary=hidden[2],
            vault_tamper=hidden[0],
            slop_ok=slop[0],
            slop_findings=slop[1],
            slop_blocking=slop[2],
        )

    def _observe(self, turn: TurnResult) -> Observation:
        state = self.state
        assert state is not None
        cfg = self.config
        files = evidence.changed_files(self.repo, state.baseline_commit)
        work = [task for task in cfg.tasks if task.kind == "work"]
        constraints = [
            task for task in cfg.constraints if task.kind != "work"
        ]
        self._verify_timeouts = set()
        self._test_timed_out = False
        hits, verifications, candidate_done = self._verify_work(
            work, files, state
        )
        constraint_results = self._verify_constraints(
            constraints, files, state
        )
        claimed = evidence.claimed_done(turn.output)
        test, run_suite = self._select_test(
            state, candidate_done, claimed
        )
        self._verify_results = verifications
        self._constraint_results = constraint_results
        assert self.paths is not None
        write_json_atomic(
            self.paths.root / "verify_cache.json", self._verify_cache
        )
        test_tamper = bool(
            state.test_globs and state.baseline_test_hash
        ) and (
            evidence.hash_globs(self.repo, state.test_globs)
            != state.baseline_test_hash
        )
        config_tamper = bool(
            state.test_config_globs and state.baseline_test_config_hash
        ) and (
            evidence.hash_globs(self.repo, state.test_config_globs)
            != state.baseline_test_config_hash
        )
        tamper = test_tamper or config_tamper
        contract_tamper = bool(
            cfg.contract_path
            and state.contract_hash
            and Path(cfg.contract_path).exists()
            and file_sha256(cfg.contract_path) != state.contract_hash
        )
        integrity_ok = not contract_tamper
        hidden = self._hidden_probe(state)
        slop = self._scan_slop()
        return self._build_observation(
            turn,
            state,
            files,
            work,
            constraints,
            hits,
            verifications,
            constraint_results,
            test,
            run_suite,
            claimed,
            hidden,
            slop,
            tamper,
            contract_tamper,
            integrity_ok,
        )
