"""SPEC §5."""
import pytest

from gnl import faults, inject
from gnl.events import EventLog

TYPES = ["ecc_uncorrectable", "gpu_missing", "over_temp", "slow_gpu"]


def path(state_dir):
    return state_dir / "faults.json"


def test_missing_file_means_no_faults(state_dir):
    assert faults.load(path(state_dir)) == []


@pytest.mark.parametrize("kind", TYPES + ["xid"])
def test_inject_then_load_is_simulated(state_dir, kind):
    code = 79 if kind == "xid" else None
    assert faults.inject(path(state_dir), kind, code) is True
    [f] = faults.load(path(state_dir))
    assert (f.fault, f.code, f.simulated) == (kind, code, True)
    assert f.since


def test_inject_twice_changes_nothing(state_dir):
    faults.inject(path(state_dir), "xid", 79)
    first = path(state_dir).read_text()
    assert faults.inject(path(state_dir), "xid", 79) is False
    assert path(state_dir).read_text() == first


def test_clear(state_dir):
    faults.inject(path(state_dir), "xid", 79)
    faults.inject(path(state_dir), "xid", 48)
    faults.inject(path(state_dir), "over_temp")
    assert faults.clear(path(state_dir), "xid", 79) is True
    assert [(f.fault, f.code) for f in faults.load(path(state_dir))] == [("xid", 48), ("over_temp", None)]
    assert faults.clear(path(state_dir), "slow_gpu") is False
    assert faults.clear(path(state_dir), everything=True) is True
    assert faults.load(path(state_dir)) == []


@pytest.mark.parametrize("kind,code", [("xid", None), ("over_temp", 5), ("nonsense", None)])
def test_bad_injection_rejected(state_dir, kind, code):
    with pytest.raises(ValueError):
        faults.inject(path(state_dir), kind, code)


@pytest.mark.parametrize("content", ["{not json", '{"faults": [{"type": "nonsense"}]}', "[1,2]"])
def test_malformed_file_is_check_error_only(state_dir, content):
    path(state_dir).write_text(content)
    [f] = faults.load(path(state_dir))
    assert f.fault == "check_error"
    assert not f.simulated


def test_cli_logs_simulated_events(state_dir, capsys):
    assert inject.main(["inject", "xid", "--code", "79"]) == 0
    assert "SIMULATED" in capsys.readouterr().out
    assert inject.main(["clear", "--all"]) == 0
    rows = EventLog(state_dir / "events.csv", "gpunode01").rows()
    assert [r["event"] for r in rows] == ["inject", "clear"]
    assert all(r["simulated"] == "true" and "SIMULATED" in r["fault"] for r in rows)


def test_cli_xid_needs_code(state_dir):
    assert inject.main(["inject", "xid"]) != 0
