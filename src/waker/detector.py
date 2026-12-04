"""Pure diagnosis: Observation -> Diagnosis.

No I/O, no subprocess, no clock. Every branch is testable in isolation.

Priority order (deviates from the design table in one place on purpose:
``BREAKER`` must be evaluated before ``PARTIAL``, otherwise a run that reached
``max_kicks`` would return ``PARTIAL`` forever and never stop).
"""

from __future__ import annotations

from typing import Callable

from .models import Diagnosis, Observation


def _vault_tamper(obs: Observation) -> bool:
    return obs.vault_tamper


def _contract_tamper(obs: Observation) -> bool:
    return obs.contract_tamper


def _tamper(obs: Observation) -> bool:
    return obs.tamper


def _timeout(obs: Observation) -> bool:
    return obs.turn_timed_out or bool(
        obs.max_wall_clock and obs.elapsed_total >= obs.max_wall_clock
    )


def _alive(obs: Observation) -> bool:
    return obs.turn_state == "running" and obs.last_event_age < obs.alive_threshold


def _blocked(obs: Observation) -> bool:
    return bool(obs.blocked_reason)


def _frozen(obs: Observation) -> bool:
    if obs.turn_state != "running" or obs.last_event_age < obs.freeze_after:
        return False
    return obs.prev_diff_hash is None or obs.diff_hash == obs.prev_diff_hash


def _done(obs: Observation) -> bool:
    test_ok = (not obs.has_test) or obs.test_exit == 0
    return (
        obs.all_tasks_done
        and test_ok
        and obs.integrity_ok
        and obs.hidden_ok
        and not obs.slop_blocking
    )


def _cost_breaker(obs: Observation) -> bool:
    return obs.max_cost_usd > 0 and obs.cost_usd >= obs.max_cost_usd


def _hidden_suspect(obs: Observation) -> bool:
    return obs.hidden_suspect


def _hidden_fail(obs: Observation) -> bool:
    return obs.hidden_failed > 0


def _slop(obs: Observation) -> bool:
    return obs.slop_blocking


def _suspect_test(obs: Observation) -> bool:
    return obs.suspect_test


def _false_done(obs: Observation) -> bool:
    return obs.claimed_done and obs.has_test and obs.test_exit != 0


def _thrash(obs: Observation) -> bool:
    return obs.same_fingerprint_streak >= 2


def _stall(obs: Observation) -> bool:
    return obs.same_fingerprint_streak >= 1 and obs.elapsed >= obs.stall_after


def _breaker(obs: Observation) -> bool:
    return obs.kicks >= obs.max_kicks


_CHECKS: tuple[tuple[Callable[[Observation], bool], Diagnosis], ...] = (
    (_vault_tamper, Diagnosis.VAULT_TAMPER),
    (_contract_tamper, Diagnosis.CONTRACT_TAMPER),
    (_tamper, Diagnosis.TAMPER),
    (_timeout, Diagnosis.TIMEOUT),
    (_alive, Diagnosis.ALIVE),
    (_blocked, Diagnosis.BLOCKED),
    (_frozen, Diagnosis.FROZEN),
    (_done, Diagnosis.DONE),
    (_cost_breaker, Diagnosis.BREAKER),
    (_hidden_suspect, Diagnosis.SUSPECT_TEST),
    (_hidden_fail, Diagnosis.HIDDEN_FAIL),
    (_slop, Diagnosis.SLOP),
    (_suspect_test, Diagnosis.SUSPECT_TEST),
    (_false_done, Diagnosis.FALSE_DONE),
    (_thrash, Diagnosis.THRASH),
    (_stall, Diagnosis.STALL),
    (_breaker, Diagnosis.BREAKER),
)


def diagnose(obs: Observation) -> Diagnosis:
    for predicate, diagnosis in _CHECKS:
        if predicate(obs):
            return diagnosis
    return Diagnosis.PARTIAL


def is_terminal(diag: Diagnosis) -> bool:
    from .models import TERMINAL

    return diag in TERMINAL
