"""SPEC §8."""
from types import SimpleNamespace

import pytest
from conftest import FakeSlurm

from gnl import burn_in
from gnl.events import EventLog

PASS = SimpleNamespace(passed=True, failures=[], tflops=1.0)
FAIL = SimpleNamespace(passed=False, failures=["memory: 1 mismatch"], tflops=1.0)
CLEAN = SimpleNamespace(action=None, findings=[])
DIRTY = SimpleNamespace(action="drain", findings=[])
WARN = SimpleNamespace(action="warn", findings=[])


def gate(tmp_path, slurm, result=PASS, health=CLEAN):
    ran = []
    log = EventLog(tmp_path / "e.csv", "gpunode01")
    ok, why = burn_in.return_to_service(
        slurm, log, run_burn_in=lambda: ran.append(1) or result, evaluate_health=lambda: health)
    return ok, why, bool(ran), [r["event"] for r in log.rows()]


def drained():
    return FakeSlurm(state="drained", reason="gnl: SIMULATED xid=79")


@pytest.mark.parametrize("health", [CLEAN, WARN])
def test_resumes_when_all_conditions_hold(tmp_path, health):
    slurm = drained()
    ok, _, ran, events = gate(tmp_path, slurm, health=health)
    assert ok and ran and slurm.calls == [("resume", "")]
    assert events == ["burn_in_start", "burn_in_pass", "resume"]


@pytest.mark.parametrize("state", ["in_service", "draining", "down", "unknown"])
def test_only_a_drained_node(tmp_path, state):
    slurm = FakeSlurm(state=state, reason="gnl: x")
    ok, _, ran, _ = gate(tmp_path, slurm)
    assert not ok and not ran and slurm.calls == []


def test_human_drain_is_not_resumed(tmp_path):
    slurm = FakeSlurm(state="drained", reason="maintenance by ops")
    ok, why, ran, _ = gate(tmp_path, slurm)
    assert not ok and not ran and slurm.calls == [] and "human" in why


def test_failed_burn_in_stays_drained(tmp_path):
    slurm = drained()
    ok, why, _, events = gate(tmp_path, slurm, result=FAIL)
    assert not ok and slurm.calls == [] and "memory" in why
    assert events == ["burn_in_start", "burn_in_fail"]


def test_dirty_health_after_passing_burn_in_stays_drained(tmp_path):
    slurm = drained()
    ok, _, ran, events = gate(tmp_path, slurm, health=DIRTY)
    assert ran and not ok and slurm.calls == []
    assert "resume" not in events


def test_resume_that_does_not_take_is_a_failure(tmp_path):
    class Stuck(FakeSlurm):
        def resume(self):
            self.calls.append(("resume", ""))
            self._state = "down"

    slurm = Stuck(state="drained", reason="gnl: x")
    ok, why, _, events = gate(tmp_path, slurm)
    assert not ok and "down" in why and "resume" not in events


def test_real_resume_waits_for_the_node_to_settle(monkeypatch):
    from gnl.slurm import Slurm

    seen = iter(["down", "down", "in_service"])
    slurm = Slurm("n1")
    monkeypatch.setattr(slurm, "_scontrol", lambda *a: "")
    monkeypatch.setattr(slurm, "state", lambda: next(seen))
    slurm.resume()
    with pytest.raises(StopIteration):
        next(seen)
