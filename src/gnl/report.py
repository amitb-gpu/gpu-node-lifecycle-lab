"""Print the timeline and recovery times from events.csv (SPEC §9)."""
import argparse
from dataclasses import dataclass
from datetime import datetime

from gnl import config
from gnl.events import EventLog


@dataclass
class Incident:
    node: str
    fault: str
    drained_at: datetime
    detection_latency_s: float | None = None
    back_in_service_s: float | None = None


def _when(row) -> datetime:
    return datetime.fromisoformat(row["timestamp_utc"])


def incidents(rows) -> tuple[list[Incident], list[Incident]]:
    closed, open_, injected = [], {}, {}
    for row in rows:
        node, event = row["node"], row["event"]
        if event == "inject":
            injected.setdefault(node, []).append(row)
        elif event == "drain" and node not in open_:
            incident = Incident(node, row["fault"], _when(row))
            causes = [r for r in injected.get(node, []) if r["fault"] in row["fault"]]
            if causes:
                incident.detection_latency_s = (_when(row) - _when(causes[-1])).total_seconds()
            open_[node] = incident
        elif event == "resume" and node in open_:
            incident = open_.pop(node)
            incident.back_in_service_s = (_when(row) - incident.drained_at).total_seconds()
            closed.append(incident)
            injected[node] = []
    return closed, list(open_.values())


def _mean(values) -> str:
    values = [v for v in values if v is not None]
    return f"{sum(values) / len(values):.1f} s" if values else "n/a"


def render(rows) -> str:
    lines = [f"{'time (UTC)':<13} {'node':<11} {'event':<14} {'state':<11} {'in prev':>8}  fault"]
    for r in rows:
        spent = f"{r['time_in_prev_state_s']}s" if r["time_in_prev_state_s"] else ""
        lines.append(f"{_when(r):%H:%M:%S.%f}"[:12] + f"  {r['node']:<11} {r['event']:<14} "
                     f"{r['node_state']:<11} {spent:>8}  {r['fault']}")
    closed, still_open = incidents(rows)
    lines.append("")
    for i, inc in enumerate(closed, 1):
        latency = "n/a" if inc.detection_latency_s is None else f"{inc.detection_latency_s:.1f} s"
        lines.append(f"incident {i}: {inc.fault} | detection latency {latency} | "
                     f"detection to back in service {inc.back_in_service_s:.1f} s")
    lines.append(f"closed incidents: {len(closed)}")
    lines.append(f"mean detection latency: {_mean(i.detection_latency_s for i in closed)}")
    lines.append(f"mean detection to back in service: {_mean(i.back_in_service_s for i in closed)}")
    lines.append(f"open incidents: {len(still_open)}")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--events", default=config.state_dir() / "events.csv")
    args = ap.parse_args(argv)
    print(render(EventLog(args.events, config.node_name()).rows()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
