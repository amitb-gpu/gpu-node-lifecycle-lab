from datetime import datetime, timedelta, timezone

import pytest


class FakeSlurm:
    """Stands in for scontrol in unit tests. Same surface as gnl.slurm.Slurm."""

    def __init__(self, state="in_service", reason="", jobs=False, fail=False):
        self._state, self._reason, self.jobs, self.fail = state, reason, jobs, fail
        self.calls = []

    def state(self):
        return self._state

    def reason(self):
        return self._reason

    def drain(self, reason):
        if self.fail:
            raise RuntimeError("scontrol failed")
        self.calls.append(("drain", reason))
        self._state = "draining" if self.jobs else "drained"
        self._reason = reason

    def resume(self):
        if self.fail:
            raise RuntimeError("scontrol failed")
        self.calls.append(("resume", ""))
        self._state, self._reason = "in_service", ""


class Clock:
    def __init__(self):
        self.t = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


@pytest.fixture
def slurm():
    return FakeSlurm()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def state_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("GNL_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("GNL_NODE", "gpunode01")
    monkeypatch.delenv("GNL_LIFECYCLE_URL", raising=False)
    monkeypatch.delenv("SLURM_CONF", raising=False)
    return tmp_path
