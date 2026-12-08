"""events.csv: every state change, with time spent in the previous state (SPEC §9)."""
import csv
import fcntl
from datetime import datetime, timezone
from pathlib import Path

FIELDS = ["timestamp_utc", "node", "event", "fault", "simulated",
          "action", "node_state", "time_in_prev_state_s"]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class EventLog:
    def __init__(self, path: Path, node: str, now=utcnow):
        self.path, self.node, self.now = Path(path), node, now

    def rows(self) -> list[dict]:
        if not self.path.exists():
            return []
        with self.path.open(newline="") as fh:
            return list(csv.DictReader(fh))

    def last_state(self) -> str | None:
        mine = [r for r in self.rows() if r["node"] == self.node]
        return mine[-1]["node_state"] if mine else None

    def record(self, event: str, node_state: str, fault: str = "", simulated: bool = False,
               action: str = "", only_if_changed: bool = False) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(f"{self.path}.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)  # health check and burn-in both write
            mine = [r for r in self.rows() if r["node"] == self.node]
            if only_if_changed and mine and mine[-1]["node_state"] == node_state:
                return
            now, in_prev = self.now(), ""
            if mine and mine[-1]["node_state"] != node_state:
                began = mine[-1]
                for row in reversed(mine):
                    if row["node_state"] != mine[-1]["node_state"]:
                        break
                    began = row
                in_prev = f"{(now - datetime.fromisoformat(began['timestamp_utc'])).total_seconds():.1f}"
            new = not self.path.exists()
            with self.path.open("a", newline="") as fh:
                writer = csv.DictWriter(fh, FIELDS)
                if new:
                    writer.writeheader()
                writer.writerow({
                    "timestamp_utc": now.isoformat(timespec="milliseconds"), "node": self.node,
                    "event": event, "fault": fault, "simulated": "true" if simulated else "false",
                    "action": action, "node_state": node_state, "time_in_prev_state_s": in_prev})

    def observe(self, node_state: str) -> None:
        self.record("state_change", node_state, only_if_changed=True)
