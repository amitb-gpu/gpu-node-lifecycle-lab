"""What a lifecycle operation actually does to a node."""
import json
import subprocess
import sys

from gnl import config, faults, gpu, health_check, redfish, xid
from gnl.events import EventLog
from gnl.slurm import Slurm


class SimulatedDriver:
    """For SIMULATED inventory entries: touches no Slurm, Redfish or GPU."""

    def drain(self, reason):
        pass

    def fence(self):
        pass

    def resume(self):
        pass

    def jobs_running(self):
        return False

    def power_cycle(self):
        return {"simulated": True}

    def burn_in(self):
        return True, "SIMULATED node: no hardware to test"


class RealDriver:
    """The one real node: Slurm, the emulated BMC and the real GPU."""

    def __init__(self, node_id, bmc: redfish.Client, burn_seconds: float):
        self.slurm = Slurm(node_id)
        self.bmc, self.burn_seconds = bmc, burn_seconds
        self.events = EventLog(config.state_dir() / "events.csv", node_id)

    def drain(self, reason):
        if self.slurm.state() not in ("draining", "drained"):
            self.slurm.drain(f"gnl: {reason}")
            self.events.record("drain", self.slurm.state(), reason, "SIMULATED" in reason, "drain")

    def fence(self):
        """Keep the scheduler off the node while it is tested."""
        if self.slurm.state() == "in_service":
            self.slurm.drain("gnl: burn-in")
            self.events.observe(self.slurm.state())
        if self.slurm.state() not in ("draining", "drained"):
            raise RuntimeError(f"cannot fence: node is {self.slurm.state()}")

    def resume(self):
        state = self.slurm.state()
        if state == "in_service":
            return
        if state != "drained" or not self.slurm.reason().startswith("gnl:"):
            raise RuntimeError(f"not ours to resume: {state}, reason {self.slurm.reason()!r}")
        self.slurm.resume()
        if self.slurm.state() != "in_service":
            raise RuntimeError(f"RESUME sent but the node is {self.slurm.state()}")
        self.events.record("resume", "in_service", action="resume")

    def jobs_running(self):
        return self.slurm.state() == "draining"

    def power_cycle(self):
        return self.bmc.power_cycle()

    def burn_in(self):
        """Burn-in in a child process, then a fresh health evaluation."""
        state_dir = config.state_dir()
        started = xid.kernel_now()
        self.events.record("burn_in_start", self.slurm.state())
        done = subprocess.run(
            [sys.executable, "-m", "gnl.burn_in", "--json", "--seconds", str(self.burn_seconds)],
            capture_output=True, text=True, timeout=self.burn_seconds + 180)
        if done.returncode not in (0, 1) or not done.stdout.strip():
            raise RuntimeError(f"burn-in did not finish (rc={done.returncode}): {done.stderr[-300:]}")
        result = json.loads(done.stdout.strip().splitlines()[-1])
        passed, detail = result["passed"], "; ".join(result["failures"])
        if passed:
            health = health_check.evaluate(gpu.read_snapshot(), xid.read_kernel_log(),
                                           faults.load(state_dir / "faults.json"), started)
            if health.action == "drain":
                passed, detail = False, "health: " + "; ".join(f.label for f in health.findings)
        if passed:
            health_check.set_watermark(state_dir, started)
            detail = (f"burn-in passed: {result['matmuls']} exact matmuls, "
                      f"{result['tflops']:.2f} TFLOP/s")
        self.events.record("burn_in_pass" if passed else "burn_in_fail", self.slurm.state(),
                           "" if passed else detail, "SIMULATED" in detail)
        return passed, detail


def factory(bmc_url: str, bmc_system: str, burn_seconds: float):
    def make(node_id, simulated):
        if simulated:
            return SimulatedDriver()
        return RealDriver(node_id, redfish.Client(bmc_url, bmc_system), burn_seconds)

    return make
