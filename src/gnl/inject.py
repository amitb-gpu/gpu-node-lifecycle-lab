"""Inject or clear SIMULATED faults (SPEC §5)."""
import argparse
import os
import sys

from gnl import config, faults
from gnl.events import EventLog
from gnl.slurm import Slurm


def _node_state(events: EventLog) -> str:
    if os.environ.get("SLURM_CONF"):
        try:
            return Slurm(events.node).state()
        except Exception:
            pass
    return events.last_state() or "unknown"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)
    for name in ("inject", "clear"):
        p = sub.add_parser(name)
        p.add_argument("type", nargs="?" if name == "clear" else None, choices=faults.FAULT_TYPES)
        p.add_argument("--code", type=int)
        if name == "clear":
            p.add_argument("--all", action="store_true")
    sub.add_parser("list")
    args = ap.parse_args(argv)

    state = config.state_dir()
    state.mkdir(parents=True, exist_ok=True)
    path = state / "faults.json"
    events = EventLog(state / "events.csv", config.node_name())
    before = faults.load(path)
    try:
        if args.command == "inject":
            changed = faults.inject(path, args.type, args.code)
        elif args.command == "clear":
            if not args.all and not args.type:
                raise ValueError("give a fault type or --all")
            changed = faults.clear(path, args.type, args.code, everything=args.all)
        else:
            for f in before:
                print(f.label)
            print(f"{len(before)} active fault(s)")
            return 0
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    after = faults.load(path)
    keys = lambda items: {(f.fault, f.code) for f in items}
    if args.command == "inject":
        moved = [f for f in after if (f.fault, f.code) not in keys(before)]
    else:
        moved = [f for f in before if f.simulated and (f.fault, f.code) not in keys(after)]
    for f in moved:
        events.record(args.command, _node_state(events), f.label, True)
        print(f"{args.command}: {f.label}")
    if not changed:
        print(f"{args.command}: nothing to change")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
