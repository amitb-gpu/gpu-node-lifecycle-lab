"""SPEC §9."""
import multiprocessing

from gnl import report
from gnl.events import FIELDS, EventLog
from gnl.slurm import lifecycle_from_raw


def test_columns():
    assert FIELDS == ["timestamp_utc", "node", "event", "fault", "simulated",
                      "action", "node_state", "time_in_prev_state_s"]


def test_slurm_state_mapping():
    for raw in ["IDLE", "ALLOCATED", "MIXED", "IDLE+COMPLETING"]:
        assert lifecycle_from_raw(raw) == "in_service"
    assert lifecycle_from_raw("ALLOCATED+DRAIN") == "draining"
    assert lifecycle_from_raw("MIXED+DRAIN") == "draining"
    assert lifecycle_from_raw("IDLE+DRAIN+COMPLETING") == "draining"
    assert lifecycle_from_raw("IDLE+DRAIN") == "drained"
    assert lifecycle_from_raw("DOWN+DRAIN") == "down"
    assert lifecycle_from_raw("DOWN+NOT_RESPONDING") == "down"
    assert lifecycle_from_raw("IDLE+INVALID_REG") == "down"
    assert lifecycle_from_raw("UNKNOWN") == "unknown"


def test_time_in_previous_state(tmp_path, clock):
    log = EventLog(tmp_path / "e.csv", "n1", now=clock)
    log.record("inject", "in_service")
    clock.advance(seconds=10)
    log.record("drain", "drained")
    clock.advance(seconds=5)
    log.record("burn_in_start", "drained")
    clock.advance(seconds=60)
    log.record("resume", "in_service")
    assert [r["time_in_prev_state_s"] for r in log.rows()] == ["", "10.0", "", "65.0"]


def test_observe_only_records_changes(tmp_path, clock):
    log = EventLog(tmp_path / "e.csv", "n1", now=clock)
    for state in ["in_service", "in_service", "draining", "draining", "drained"]:
        log.observe(state)
    assert [r["node_state"] for r in log.rows()] == ["in_service", "draining", "drained"]


def test_incidents_and_means(tmp_path, clock):
    log = EventLog(tmp_path / "e.csv", "n1", now=clock)
    for latency, outage in [(10, 100), (20, 300)]:
        log.record("inject", "in_service", fault="SIMULATED xid=79", simulated=True)
        clock.advance(seconds=latency)
        log.record("drain", "drained", fault="SIMULATED xid=79", simulated=True, action="drain")
        clock.advance(seconds=outage)
        log.record("resume", "in_service")
        clock.advance(seconds=50)
    log.record("drain", "drained", fault="over_temp", action="drain")  # real, still open
    closed, still_open = report.incidents(log.rows())
    assert [(i.detection_latency_s, i.back_in_service_s) for i in closed] == [(10, 100), (20, 300)]
    assert [i.fault for i in still_open] == ["over_temp"]
    assert still_open[0].detection_latency_s is None
    text = report.render(log.rows())
    assert "mean detection latency: 15.0 s" in text
    assert "mean detection to back in service: 200.0 s" in text
    assert "open incidents: 1" in text


def _hammer(path, n):
    log = EventLog(path, "n1")
    for i in range(n):
        log.record("warn", "in_service", fault=f"f{i}," + "x" * 200)


def test_concurrent_writers(tmp_path):
    path = tmp_path / "e.csv"
    ctx = multiprocessing.get_context("spawn")
    procs = [ctx.Process(target=_hammer, args=(path, 50)) for _ in range(4)]
    for p in procs:
        p.start()
    for p in procs:
        p.join()
    rows = EventLog(path, "n1").rows()
    assert len(rows) == 200 and all(r["node"] == "n1" and r["event"] == "warn" for r in rows)
