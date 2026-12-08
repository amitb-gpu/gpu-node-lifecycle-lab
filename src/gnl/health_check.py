"""Slurm HealthCheckProgram (SPEC §6). Detects and drains; never resumes."""
import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from gnl import config, faults, gpu, rules, xid
from gnl.events import EventLog, utcnow
from gnl.findings import Finding
from gnl.slurm import Slurm

OVER_TEMP_C, HIGH_TEMP_C = 90, 85
OUT_OF_SERVICE = ("draining", "drained", "down")


@dataclass
class Report:
    findings: list[Finding]
    statuses: dict[str, str]
    action: str | None


def _watermark_path(state_dir: Path) -> Path:
    return Path(state_dir) / "xid_watermark.json"


def set_watermark(state_dir: Path, kernel_ts: float) -> None:
    """Acknowledge XIDs up to kernel_ts (valid for this boot only)."""
    _watermark_path(state_dir).write_text(json.dumps({"ts": kernel_ts, "boot_id": xid.boot_id()}))


def get_watermark(state_dir: Path) -> float:
    try:
        mark = json.loads(_watermark_path(state_dir).read_text())
    except (OSError, ValueError):
        return -1.0
    return mark["ts"] if mark.get("boot_id") == xid.boot_id() else -1.0


def evaluate(snapshot, log, simulated, watermark: float = -1.0, expected_gpus: int = 1) -> Report:
    """Pure decision step: readings in, findings and action out."""
    found, status = [], {}
    missing = snapshot.nvml_error is not None or snapshot.device_count < expected_gpus
    status["gpu_visible"] = "fault" if missing else "ok"
    if missing:
        detail = snapshot.nvml_error or f"NVML sees {snapshot.device_count} of {expected_gpus} GPUs"
        found.append(Finding("gpu_missing", detail=detail))

    def source(name, value, fault, detail):
        status[name] = "unsupported" if value is None else "fault" if fault else "ok"
        if fault:
            found.append(Finding(fault, detail=detail))

    temp = snapshot.temperature_c
    temp_fault = None
    if temp is not None and temp >= HIGH_TEMP_C:
        temp_fault = "over_temp" if temp >= OVER_TEMP_C else "high_temp"
    source("temperature", temp, temp_fault, f"{temp} C")
    ecc = snapshot.ecc_uncorrectable
    source("ecc", ecc, "ecc_uncorrectable" if ecc else None, f"{ecc} uncorrectable")
    retired = snapshot.retired_pending
    source("retired_pages", retired, "retired_pages_pending" if retired else None, "pending")
    remap = None if snapshot.remap_failed is None else (
        "row_remap_failed" if snapshot.remap_failed else
        "row_remap_pending" if snapshot.remap_pending else False)
    source("row_remap", remap, remap or None, "row remapper")
    found += [Finding("check_error", detail=e) for e in snapshot.errors]

    latest = {code: (ts, line) for ts, code, line in xid.parse(log.text) if ts > watermark}
    for code, (ts, line) in latest.items():
        found.append(Finding("xid", code, detail=line, since=f"kernel+{ts}@{xid.boot_id()}"))
    status["kernel_log"] = "fault" if latest else log.status

    found += simulated
    return Report(found, status, rules.overall(found))


def _key(f: Finding) -> str:
    return f"{f.fault}:{f.code}:{'sim' if f.simulated else 'real'}"


def run_once(snapshot, log, state_dir, slurm, reporter=None, expected_gpus: int = 1):
    """One health check: evaluate, act, record. Returns (exit_code, Report)."""
    state_dir = Path(state_dir)
    events = EventLog(state_dir / "events.csv", config.node_name())
    memory_path = state_dir / "health_state.json"
    try:
        memory = json.loads(memory_path.read_text())
    except (OSError, ValueError):
        memory = {}
    first_seen, warned = memory.get("first_seen", {}), set(memory.get("warned", []))

    report = evaluate(snapshot, log, faults.load(state_dir / "faults.json"),
                      get_watermark(state_dir), expected_gpus)
    for f in report.findings:
        if not f.since:
            f.since = first_seen.setdefault(_key(f), utcnow().isoformat())
    current = {_key(f) for f in report.findings}
    first_seen = {k: v for k, v in first_seen.items() if k in current}

    print(f"{utcnow():%FT%TZ} health: " + " ".join(f"{k}={v}" for k, v in report.statuses.items()))
    for f in report.findings:
        print(f"  {f.action:<6} {f.label}" + (f" - {f.detail}" if f.detail else ""))

    rc = 0
    drains = [f for f in report.findings if f.action == rules.DRAIN]
    held, handled = False, False
    if drains and reporter is not None:
        try:
            for f in drains:
                reply = reporter(f, f"{config.node_name()}:{f.fault}:{f.code}:{f.since}")
                held = held or bool(reply.get("held"))
            handled = True
        except (ConnectionError, OSError) as exc:
            print(f"  lifecycle service unreachable ({exc}); draining directly")

    try:
        if held:
            print("  HELD by the mass-event guardrail: not draining, a human must approve")
            for f in drains:
                if f"held:{_key(f)}" not in warned:
                    events.record("warn", slurm.state(), f.label, f.simulated, "held")
                    warned.add(f"held:{_key(f)}")
        elif drains:
            # Also covers a service that answered but did not drain: if the node
            # still takes work while we are looking at the fault, drain it here.
            if slurm.state() in OUT_OF_SERVICE:
                how = "handled by the lifecycle service" if handled else "already out of service"
                print(f"  node {how} (reason: {slurm.reason()}); nothing to do")
            else:
                reason = "; ".join(f.label for f in drains)
                slurm.drain(f"gnl: {reason}")
                events.record("drain", slurm.state(), reason,
                              any(f.simulated for f in drains), rules.DRAIN)
                print(f"  drained: gnl: {reason}")
        for f in report.findings:
            if f.action == rules.WARN and _key(f) not in warned:
                events.record("warn", slurm.state(), f.label, f.simulated, rules.WARN)
                warned.add(_key(f))
        events.observe(slurm.state())
    except Exception as exc:  # scontrol down or refused: say so and fail
        print(f"  ERROR talking to Slurm: {exc}")
        rc = 1 if drains and not held else 0

    warned = {w for w in warned if w.removeprefix("held:") in current}
    memory_path.write_text(json.dumps({"first_seen": first_seen, "warned": sorted(warned)}))
    return rc, report


def http_reporter(base_url: str, node: str):
    def report(finding: Finding, fault_id: str) -> dict:
        body = json.dumps({"fault_id": fault_id, "fault": finding.fault,
                           "code": finding.code, "simulated": finding.simulated}).encode()
        request = urllib.request.Request(f"{base_url}/nodes/{node}/faults", body,
                                         {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return json.load(response)
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            raise ConnectionError(str(exc)) from exc

    return report


def main() -> int:
    url = os.environ.get("GNL_LIFECYCLE_URL")
    rc, _ = run_once(gpu.read_snapshot(), xid.read_kernel_log(), config.state_dir(),
                     Slurm(config.node_name()),
                     reporter=http_reporter(url, config.node_name()) if url else None)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
