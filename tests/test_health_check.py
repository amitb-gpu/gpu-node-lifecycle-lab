"""SPEC §3 and §6."""
import pytest
from conftest import FakeSlurm

from gnl import faults, health_check
from gnl.events import EventLog
from gnl.gpu import GpuSnapshot
from gnl.xid import KernelLog, parse


def healthy(**kw):
    """What this GeForce card reports: temperature only, the rest unsupported."""
    base = dict(nvml_error=None, device_count=1, temperature_c=40, ecc_uncorrectable=None,
                retired_pending=None, remap_pending=None, remap_failed=None)
    base.update(kw)
    return GpuSnapshot(**base)


BLIND = KernelLog("blind", "")


def run(state_dir, slurm, snapshot=None, log=BLIND, reporter=None):
    return health_check.run_once(snapshot or healthy(), log, state_dir, slurm, reporter=reporter)


def events(state_dir):
    return EventLog(state_dir / "events.csv", "gpunode01").rows()


def test_healthy_gpu_no_action(state_dir, slurm):
    code, report = run(state_dir, slurm)
    assert (code, report.action, report.findings, slurm.calls) == (0, None, [], [])


def test_unsupported_is_never_reported_ok(state_dir, slurm):
    _, report = run(state_dir, slurm)
    assert report.statuses["ecc"] == "unsupported"
    assert report.statuses["retired_pages"] == "unsupported"
    assert report.statuses["row_remap"] == "unsupported"
    assert report.statuses["kernel_log"] == "blind"
    assert report.statuses["gpu_visible"] == "ok"
    assert report.statuses["temperature"] == "ok"


@pytest.mark.parametrize("kind,code", [
    ("xid", 79), ("xid", 48), ("ecc_uncorrectable", None),
    ("gpu_missing", None), ("over_temp", None), ("slow_gpu", None),
])
def test_each_simulated_fault_drains_with_label(state_dir, slurm, capsys, kind, code):
    faults.inject(state_dir / "faults.json", kind, code)
    rc, report = run(state_dir, slurm)
    assert (rc, report.action) == (0, "drain")
    [(verb, reason)] = slurm.calls
    assert verb == "drain" and reason.startswith("gnl: SIMULATED ")
    assert "SIMULATED" in capsys.readouterr().out
    [row] = [r for r in events(state_dir) if r["event"] == "drain"]
    assert row["simulated"] == "true" and "SIMULATED" in row["fault"]


@pytest.mark.parametrize("snapshot,fault", [
    (healthy(temperature_c=95), "over_temp"),
    (healthy(device_count=0), "gpu_missing"),
    (healthy(nvml_error="Driver Not Loaded", device_count=0, temperature_c=None), "gpu_missing"),
    (healthy(ecc_uncorrectable=2), "ecc_uncorrectable"),
    (healthy(retired_pending=True), "retired_pages_pending"),
    (healthy(remap_failed=True), "row_remap_failed"),
])
def test_real_faults_drain_without_simulated_label(state_dir, slurm, snapshot, fault):
    _, report = run(state_dir, slurm, snapshot)
    assert fault in [f.fault for f in report.findings]
    assert report.action == "drain"
    assert "SIMULATED" not in slurm.calls[0][1]


def test_high_temp_warns_once(state_dir, slurm):
    for _ in range(3):
        _, report = run(state_dir, slurm, healthy(temperature_c=87))
    assert report.action == "warn" and slurm.calls == []
    assert len([r for r in events(state_dir) if r["event"] == "warn"]) == 1


def test_warn_again_after_it_went_away(state_dir, slurm):
    run(state_dir, slurm, healthy(temperature_c=87))
    run(state_dir, slurm, healthy(temperature_c=40))
    run(state_dir, slurm, healthy(temperature_c=87))
    assert len([r for r in events(state_dir) if r["event"] == "warn"]) == 2


def test_application_xid_is_ignored(state_dir, slurm):
    faults.inject(state_dir / "faults.json", "xid", 13)
    rc, report = run(state_dir, slurm)
    assert (rc, report.action, slurm.calls) == (0, "ignore", [])


def test_drain_is_idempotent(state_dir, slurm):
    faults.inject(state_dir / "faults.json", "xid", 79)
    for _ in range(3):
        run(state_dir, slurm)
    assert len(slurm.calls) == 1
    assert len([r for r in events(state_dir) if r["event"] == "drain"]) == 1


def test_human_drain_reason_is_left_alone(state_dir):
    slurm = FakeSlurm(state="drained", reason="maintenance by ops")
    faults.inject(state_dir / "faults.json", "xid", 79)
    rc, _ = run(state_dir, slurm)
    assert (rc, slurm.calls, slurm.reason()) == (0, [], "maintenance by ops")


def test_never_resumes(state_dir):
    slurm = FakeSlurm(state="drained", reason="gnl: SIMULATED xid=79")
    run(state_dir, slurm)
    assert slurm.calls == [] and slurm.state() == "drained"


def test_failed_drain_exits_nonzero(state_dir):
    faults.inject(state_dir / "faults.json", "xid", 79)
    rc, _ = run(state_dir, FakeSlurm(fail=True))
    assert rc == 1


def test_records_state_change_made_by_slurm(state_dir):
    slurm = FakeSlurm(jobs=True)
    faults.inject(state_dir / "faults.json", "xid", 79)
    run(state_dir, slurm)
    slurm._state = "drained"  # the last job ended
    run(state_dir, slurm)
    assert [r["node_state"] for r in events(state_dir) if r["event"] == "state_change"] == ["drained"]


# --- lifecycle service reporting (SPEC §11.3) ---

def test_reports_to_service_instead_of_draining(state_dir, slurm):
    seen = []

    def service(f, fid):
        seen.append((f.fault, fid))
        slurm.drain("gnl: drained by the service")
        return {"held": False}

    faults.inject(state_dir / "faults.json", "xid", 79)
    run(state_dir, slurm, reporter=service)
    assert slurm.calls == [("drain", "gnl: drained by the service")] and seen[0][0] == "xid"


def test_drains_if_the_service_did_not_and_the_node_still_takes_work(state_dir, slurm):
    faults.inject(state_dir / "faults.json", "xid", 79)
    run(state_dir, slurm, reporter=lambda f, fid: {"held": False, "duplicate": True})
    assert [c[0] for c in slurm.calls] == ["drain"]


def test_same_occurrence_keeps_same_fault_id(state_dir, slurm):
    ids = []
    faults.inject(state_dir / "faults.json", "xid", 79)
    for _ in range(2):
        run(state_dir, slurm, reporter=lambda f, fid: ids.append(fid) or {"held": False})
    assert len(set(ids)) == 1


def test_held_by_guardrail_means_no_drain(state_dir, slurm):
    faults.inject(state_dir / "faults.json", "xid", 79)
    rc, _ = run(state_dir, slurm, reporter=lambda f, fid: {"held": True})
    assert (rc, slurm.calls) == (0, [])


def test_unreachable_service_drains_directly(state_dir, slurm):
    def down(f, fid):
        raise ConnectionError("refused")

    faults.inject(state_dir / "faults.json", "xid", 79)
    run(state_dir, slurm, reporter=down)
    assert slurm.calls[0][0] == "drain"


# --- kernel log XIDs ---

LOG = """[  100.000000] NVRM: Xid (PCI:0000:02:00): 13, pid=1, Graphics Exception
[  200.500000] NVRM: Xid (PCI:0000:02:00): 79, pid='<unknown>', GPU has fallen off the bus.
[  300.000000] usb 1-1: new device
"""


def test_parse_xid_lines():
    assert [(ts, code) for ts, code, _ in parse(LOG)] == [(100.0, 13), (200.5, 79)]


def test_real_xid_in_log_drains(state_dir, slurm):
    _, report = run(state_dir, slurm, log=KernelLog("ok", LOG))
    assert report.statuses["kernel_log"] == "fault"
    assert report.action == "drain" and "SIMULATED" not in slurm.calls[0][1]


def test_acknowledged_xids_are_not_redetected(state_dir, slurm):
    health_check.set_watermark(state_dir, 250.0)
    _, report = run(state_dir, slurm, log=KernelLog("ok", LOG))
    assert report.findings == [] and report.statuses["kernel_log"] == "ok"


def test_unreadable_log(state_dir, slurm):
    _, report = run(state_dir, slurm, log=KernelLog("unreadable", ""))
    assert report.statuses["kernel_log"] == "unreadable"


@pytest.mark.gpu
def test_real_nvml_snapshot_on_this_machine():
    from gnl import gpu

    snap = gpu.read_snapshot()
    assert snap.nvml_error is None and snap.device_count >= 1
    assert 0 < snap.temperature_c < 90
