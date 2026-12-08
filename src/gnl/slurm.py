"""The three things the lab needs from Slurm, through scontrol."""
import re
import subprocess
import time


def lifecycle_from_raw(raw: str) -> str:
    """Map a scontrol State= string such as IDLE+DRAIN onto the lab's view."""
    base, *flags = raw.rstrip("*~#!%$@^-").split("+")
    if base == "DOWN" or {"NOT_RESPONDING", "INVALID_REG", "INVALID"} & set(flags):
        return "down"
    if base == "UNKNOWN":
        return "unknown"
    if "DRAIN" in flags:
        busy = base in ("ALLOCATED", "MIXED") or "COMPLETING" in flags
        return "draining" if busy else "drained"
    return "in_service"


class Slurm:
    def __init__(self, node: str):
        self.node = node

    def _scontrol(self, *args: str) -> str:
        done = subprocess.run(["scontrol", *args], capture_output=True, text=True, timeout=20)
        if done.returncode != 0:
            raise RuntimeError(f"scontrol {' '.join(args)}: {done.stderr.strip()}")
        return done.stdout

    def _show(self) -> str:
        return self._scontrol("show", "node", self.node)

    def state(self) -> str:
        match = re.search(r"\bState=(\S+)", self._show())
        if not match:
            raise RuntimeError(f"node {self.node} not found")
        return lifecycle_from_raw(match.group(1))

    def reason(self) -> str:
        match = re.search(r"^\s*Reason=(.*)$", self._show(), re.MULTILINE)
        return re.sub(r"\s*\[[^\]]*@[^\]]*\]$", "", match.group(1).strip()) if match else ""

    def drain(self, reason: str) -> None:
        self._scontrol("update", f"NodeName={self.node}", "State=DRAIN", f"Reason={reason}")

    def resume(self, settle_s: float = 30.0) -> None:
        self._scontrol("update", f"NodeName={self.node}", "State=RESUME")
        # Slurm reports IDLE+NOT_RESPONDING until it next hears from slurmd.
        deadline = time.monotonic() + settle_s
        while self.state() != "in_service" and time.monotonic() < deadline:
            time.sleep(0.5)
