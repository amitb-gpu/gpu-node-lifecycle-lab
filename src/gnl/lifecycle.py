"""Node lifecycle state machine and mass-event guardrail (SPEC §11.2, §11.4).

State only advances after the side effect behind it has succeeded, so a failed
drain, power cycle, burn-in or resume can simply be retried.
"""
import json
import os
import threading
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from pathlib import Path

from gnl.events import utcnow
from gnl.findings import Finding


class State(Enum):
    NEW = "NEW"
    BURN_IN = "BURN_IN"
    HEALTHY = "HEALTHY"
    IN_SERVICE = "IN_SERVICE"
    DRAINING = "DRAINING"
    REPAIR = "REPAIR"
    RETIRED = "RETIRED"


S = State
TRANSITIONS = frozenset({
    (S.NEW, S.BURN_IN), (S.BURN_IN, S.HEALTHY), (S.BURN_IN, S.REPAIR),
    (S.HEALTHY, S.IN_SERVICE), (S.HEALTHY, S.DRAINING), (S.IN_SERVICE, S.DRAINING),
    (S.DRAINING, S.REPAIR), (S.REPAIR, S.BURN_IN), (S.REPAIR, S.RETIRED),
})
RETIRE_AFTER, WINDOW = 3, timedelta(days=30)


class InvalidTransition(Exception):
    pass


class SideEffectFailed(Exception):
    pass


class GuardrailError(Exception):
    pass


class UnknownNode(Exception):
    pass


@dataclass
class Node:
    node_id: str
    simulated: bool = False
    state: State = State.NEW
    history: list = field(default_factory=list)
    faults: list = field(default_factory=list)
    held: bool = False           # a drain is waiting for a human
    out_for_fault: bool = False  # counts toward the guardrail limit
    repaired: bool = False       # power cycle done during this stay in REPAIR
    last_repair: dict = field(default_factory=dict)  # what the BMC reported

    def to_dict(self) -> dict:
        return {**asdict(self), "state": self.state.value}


class Fleet:
    def __init__(self, driver_factory, max_out: int = 2, now=utcnow, store: Path | None = None):
        self._factory, self.max_out, self.now = driver_factory, max_out, now
        self.store = Path(store) if store else None
        self.tripped = False
        self._nodes: dict[str, Node] = {}
        self._drivers: dict = {}
        self._busy: set[str] = set()
        self._lock = threading.RLock()
        self._load()

    # --- persistence ---

    def _load(self) -> None:
        if not (self.store and self.store.exists()):
            return
        data = json.loads(self.store.read_text())
        self.tripped = data["tripped"]
        for raw in data["nodes"]:
            self._nodes[raw["node_id"]] = Node(**{**raw, "state": State(raw["state"])})

    def _save(self) -> None:
        if not self.store:
            return
        tmp = self.store.with_suffix(".tmp")
        tmp.write_text(json.dumps(
            {"tripped": self.tripped, "nodes": [n.to_dict() for n in self._nodes.values()]}, indent=2))
        os.replace(tmp, self.store)

    # --- basics ---

    def register(self, node_id: str, simulated: bool = False) -> Node:
        with self._lock:
            node = self._nodes.get(node_id)
            if node is None:
                node = self._nodes[node_id] = Node(node_id, simulated)
                self._save()
            elif node.simulated != simulated:
                raise ValueError(f"{node_id} is already registered with simulated={node.simulated}")
            return node

    def node(self, node_id: str) -> Node:
        try:
            return self._nodes[node_id]
        except KeyError:
            raise UnknownNode(node_id) from None

    def nodes(self) -> list[Node]:
        return list(self._nodes.values())

    def driver(self, node_id: str):
        node = self.node(node_id)
        if node_id not in self._drivers:
            self._drivers[node_id] = self._factory(node_id, node.simulated)
        return self._drivers[node_id]

    def repeat_offender(self, node: Node) -> bool:
        cutoff = self.now() - WINDOW
        incidents = [h for h in node.history
                     if h["to"] == S.DRAINING.value and datetime.fromisoformat(h["at"]) >= cutoff]
        return len(incidents) >= RETIRE_AFTER

    def transition(self, node_id: str, to: State, reason: str = "") -> bool:
        """Move the state machine. No side effects. False if already there."""
        with self._lock:
            node = self.node(node_id)
            if node.state is to:
                return False
            if (node.state, to) not in TRANSITIONS:
                raise InvalidTransition(f"{node_id}: {node.state.value} -> {to.value} is not allowed")
            if node.state is S.REPAIR and to is S.BURN_IN and self.repeat_offender(node):
                raise InvalidTransition(f"{node_id}: repeat offender, it can only be retired")
            node.history.append({"from": node.state.value, "to": to.value,
                                 "at": self.now().isoformat(), "reason": reason})
            node.state = to
            if to is S.DRAINING:
                node.out_for_fault, node.held = True, False
            elif to is S.IN_SERVICE:
                node.out_for_fault = False
            elif to is S.REPAIR:
                node.repaired = False
            self._save()
            return True

    @contextmanager
    def _working(self, node_id: str):
        """One slow operation per node at a time, without blocking the fleet."""
        with self._lock:
            if node_id in self._busy:
                raise InvalidTransition(f"{node_id}: another operation is in progress")
            self._busy.add(node_id)
        try:
            yield
        except (InvalidTransition, GuardrailError):
            raise
        except Exception as exc:
            raise SideEffectFailed(f"{node_id}: {exc}") from exc
        finally:
            with self._lock:
                self._busy.discard(node_id)

    # --- gated operations ---

    def _drain(self, node: Node, reason: str) -> None:
        try:
            self.driver(node.node_id).drain(reason)
        except Exception as exc:
            raise SideEffectFailed(f"{node.node_id}: drain failed: {exc}") from exc
        self.transition(node.node_id, S.DRAINING, reason)

    def report_fault(self, node_id: str, fault_id: str, fault: str,
                     code: int | None = None, simulated: bool = False) -> dict:
        with self._lock:
            node = self.node(node_id)
            finding = Finding(fault, code, simulated=simulated or node.simulated)
            action = finding.action

            def reply(duplicate=False):
                return {"action": action, "state": node.state.value, "held": node.held,
                        "duplicate": duplicate}

            if any(f["fault_id"] == fault_id for f in node.faults):
                return reply(duplicate=True)
            record = {"fault_id": fault_id, "label": finding.label, "action": action,
                      "at": self.now().isoformat()}
            if action == "drain" and node.state in (S.IN_SERVICE, S.HEALTHY):
                out = sum(n.out_for_fault and n.state is not S.RETIRED for n in self._nodes.values())
                if self.tripped or out + 1 > self.max_out:
                    self.tripped, node.held = True, True
                else:
                    self._drain(node, finding.label)  # raises: fault not recorded, retry works
            node.faults.append(record)
            self._save()
            return reply()

    def repair(self, node_id: str) -> Node:
        node = self.node(node_id)
        with self._working(node_id):
            if node.state is S.RETIRED or (node.state is S.REPAIR and node.repaired):
                return node
            if node.state is S.DRAINING:
                if self.driver(node_id).jobs_running():
                    raise InvalidTransition(f"{node_id}: jobs are still running")
                self.transition(node_id, S.REPAIR, "drained, starting repair")
            elif node.state is not S.REPAIR:
                raise InvalidTransition(f"{node_id}: cannot repair a node in {node.state.value}")
            if self.repeat_offender(node):
                self.transition(node_id, S.RETIRED, f"{RETIRE_AFTER} incidents in {WINDOW.days} days")
                return node
            node.last_repair = self.driver(node_id).power_cycle()
            node.repaired = True
            self._save()
        return node

    def burn_in(self, node_id: str) -> Node:
        node = self.node(node_id)
        with self._working(node_id):
            if node.state is S.HEALTHY:
                return node
            if node.state is S.REPAIR and not node.repaired:
                raise InvalidTransition(f"{node_id}: repair has not been completed")
            if node.state not in (S.NEW, S.REPAIR, S.BURN_IN):
                raise InvalidTransition(f"{node_id}: cannot burn in a node in {node.state.value}")
            self.driver(node_id).fence()
            if self.driver(node_id).jobs_running():
                raise InvalidTransition(f"{node_id}: jobs are still running")
            self.transition(node_id, S.BURN_IN, "burn-in started")
            passed, detail = self.driver(node_id).burn_in()
            self.transition(node_id, S.HEALTHY if passed else S.REPAIR, detail)
        return node

    def activate(self, node_id: str) -> Node:
        node = self.node(node_id)
        with self._working(node_id):
            if node.state is S.IN_SERVICE:
                return node
            if node.state is not S.HEALTHY or node.held:
                why = "held by the guardrail" if node.held else f"in {node.state.value}"
                raise InvalidTransition(f"{node_id}: cannot activate, it is {why}")
            self.driver(node_id).resume()
            self.transition(node_id, S.IN_SERVICE, "returned to service")
        return node

    # --- guardrail ---

    def guardrail(self) -> dict:
        return {"limit": self.max_out, "tripped": self.tripped,
                "held": sorted(n.node_id for n in self._nodes.values() if n.held)}

    def approve(self, node_id: str, operator: str) -> Node:
        if not operator.strip():
            raise GuardrailError("a named human operator is required")
        with self._lock:
            node = self.node(node_id)
            if not node.held:
                if node.state is S.DRAINING:
                    return node
                raise GuardrailError(f"{node_id} is not held")
            labels = "; ".join(f["label"] for f in node.faults if f["action"] == "drain")
            self._drain(node, f"approved by {operator.strip()}: {labels}")
            return node

    def reset_guardrail(self, operator: str) -> dict:
        if not operator.strip():
            raise GuardrailError("a named human operator is required")
        with self._lock:
            held = self.guardrail()["held"]
            if held:
                raise GuardrailError(f"still held, approve them first: {', '.join(held)}")
            self.tripped = False
            self._save()
            return self.guardrail()
