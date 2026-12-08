"""SPEC §11.2 and §11.4. Valid transitions are written out from the spec."""
import itertools

import pytest
from fleet_helpers import fix, in_service, make_fleet

from gnl.lifecycle import GuardrailError, InvalidTransition, SideEffectFailed, State

S = State
VALID = {
    (S.NEW, S.BURN_IN), (S.BURN_IN, S.HEALTHY), (S.BURN_IN, S.REPAIR),
    (S.HEALTHY, S.IN_SERVICE), (S.HEALTHY, S.DRAINING), (S.IN_SERVICE, S.DRAINING),
    (S.DRAINING, S.REPAIR), (S.REPAIR, S.BURN_IN), (S.REPAIR, S.RETIRED),
}
INVALID = [(a, b) for a, b in itertools.product(State, State) if a != b and (a, b) not in VALID]


def at(clock, state):
    fleet, drivers = make_fleet(clock)
    fleet.register("n1")
    fleet.node("n1").state = state  # test-only shortcut to reach any state
    return fleet


def test_states():
    assert [s.name for s in State] == [
        "NEW", "BURN_IN", "HEALTHY", "IN_SERVICE", "DRAINING", "REPAIR", "RETIRED"]


@pytest.mark.parametrize("a,b", sorted(VALID, key=str), ids=str)
def test_every_valid_transition(clock, a, b):
    fleet = at(clock, a)
    assert fleet.transition("n1", b, "why") is True
    assert fleet.node("n1").state is b
    last = fleet.node("n1").history[-1]
    assert (last["from"], last["to"], last["reason"]) == (a.name, b.name, "why") and last["at"]


@pytest.mark.parametrize("a,b", INVALID, ids=str)
def test_every_invalid_transition_rejected(clock, a, b):
    fleet = at(clock, a)
    history = list(fleet.node("n1").history)
    with pytest.raises(InvalidTransition):
        fleet.transition("n1", b)
    assert fleet.node("n1").state is a and fleet.node("n1").history == history


@pytest.mark.parametrize("state", list(State), ids=str)
def test_same_state_is_a_noop(clock, state):
    fleet = at(clock, state)
    history = list(fleet.node("n1").history)
    assert fleet.transition("n1", state) is False
    assert fleet.node("n1").history == history


def test_register_is_idempotent_but_not_contradictory(clock):
    fleet, _ = make_fleet(clock)
    fleet.register("n1")
    fleet.register("n1")
    with pytest.raises(ValueError):
        fleet.register("n1", simulated=True)


def test_full_loop_and_history(clock):
    fleet, drivers = make_fleet(clock)
    in_service(fleet)
    fleet.report_fault("n1", "f1", "xid", 79, simulated=True)
    fix(fleet)
    assert [h["to"] for h in fleet.node("n1").history] == [
        "BURN_IN", "HEALTHY", "IN_SERVICE", "DRAINING", "REPAIR", "BURN_IN", "HEALTHY", "IN_SERVICE"]
    assert drivers["n1"].calls == ["burn_in", "resume", "drain", "power_cycle", "burn_in", "resume"]
    assert "SIMULATED" in fleet.node("n1").history[3]["reason"]


def test_operations_are_idempotent(clock):
    fleet, drivers = make_fleet(clock)
    in_service(fleet)
    for _ in range(3):
        fleet.report_fault("n1", "f1", "xid", 79)
    for _ in range(3):
        fleet.repair("n1")
    for _ in range(3):
        fleet.burn_in("n1")
    for _ in range(3):
        fleet.activate("n1")
    assert drivers["n1"].calls.count("drain") == 1
    assert drivers["n1"].calls.count("power_cycle") == 1
    assert drivers["n1"].calls.count("burn_in") == 2
    assert drivers["n1"].calls.count("resume") == 2


def test_late_retry_of_a_fault_cannot_redrain(clock):
    fleet, drivers = make_fleet(clock)
    in_service(fleet)
    fleet.report_fault("n1", "f1", "xid", 79)
    fix(fleet)
    result = fleet.report_fault("n1", "f1", "xid", 79)
    assert result["duplicate"] and fleet.node("n1").state is S.IN_SERVICE


@pytest.mark.parametrize("code,action", [(63, "warn"), (13, "ignore")])
def test_non_drain_fault_does_not_move_the_node(clock, code, action):
    fleet, drivers = make_fleet(clock)
    in_service(fleet)
    assert fleet.report_fault("n1", "f1", "xid", code)["action"] == action
    assert fleet.node("n1").state is S.IN_SERVICE and "drain" not in drivers["n1"].calls


def test_repair_waits_for_running_jobs(clock):
    fleet, drivers = make_fleet(clock)
    in_service(fleet)
    fleet.report_fault("n1", "f1", "xid", 79)
    drivers["n1"].jobs = True
    with pytest.raises(InvalidTransition):
        fleet.repair("n1")
    assert fleet.node("n1").state is S.DRAINING and "power_cycle" not in drivers["n1"].calls


def test_cannot_skip_repair_or_burn_in(clock):
    fleet, _ = make_fleet(clock)
    in_service(fleet)
    for op in (fleet.burn_in, fleet.repair):
        with pytest.raises(InvalidTransition):
            op("n1")
    fleet.report_fault("n1", "f1", "xid", 79)
    for op in (fleet.burn_in, fleet.activate):
        with pytest.raises(InvalidTransition):
            op("n1")


def test_failed_burn_in_goes_back_to_repair(clock):
    fleet, drivers = make_fleet(clock)
    fleet.register("n1")
    drivers_node = fleet.driver("n1")
    drivers_node.burn_ok = False
    fleet.burn_in("n1")
    assert fleet.node("n1").state is S.REPAIR
    with pytest.raises(InvalidTransition):  # needs another repair first
        fleet.burn_in("n1")
    drivers_node.burn_ok = True
    fleet.repair("n1")
    fleet.burn_in("n1")
    assert fleet.node("n1").state is S.HEALTHY


@pytest.mark.parametrize("step,stuck_in", [
    ("drain", S.IN_SERVICE), ("power_cycle", S.REPAIR), ("burn_in", S.BURN_IN), ("resume", S.HEALTHY)])
def test_failed_side_effect_can_be_retried(clock, step, stuck_in):
    fleet, _ = make_fleet(clock)
    in_service(fleet)
    driver = fleet.driver("n1")
    ops = {
        "drain": lambda: fleet.report_fault("n1", "f1", "xid", 79),
        "power_cycle": lambda: fleet.repair("n1"),
        "burn_in": lambda: fleet.burn_in("n1"),
        "resume": lambda: fleet.activate("n1"),
    }
    for name, op in ops.items():
        if name == step:
            break
        op()
    driver.fail = {step}
    with pytest.raises(SideEffectFailed):
        ops[step]()
    assert fleet.node("n1").state is stuck_in
    driver.fail = set()
    before = driver.calls.count(step)
    ops[step]()
    assert driver.calls.count(step) == before + 1


def test_third_incident_in_30_days_retires(clock):
    fleet, drivers = make_fleet(clock)
    in_service(fleet)
    for i in (1, 2):
        fleet.report_fault("n1", f"f{i}", "xid", 79)
        fix(fleet)
        clock.advance(days=5)
    fleet.report_fault("n1", "f3", "xid", 79)
    fleet.repair("n1")
    assert fleet.node("n1").state is S.RETIRED
    assert drivers["n1"].calls.count("power_cycle") == 2
    for op in (fleet.burn_in, fleet.activate):
        with pytest.raises(InvalidTransition):
            op("n1")


def test_old_incidents_do_not_count(clock):
    fleet, _ = make_fleet(clock)
    in_service(fleet)
    for i in range(4):
        fleet.report_fault("n1", f"f{i}", "xid", 79)
        fix(fleet)
        clock.advance(days=20)
    assert fleet.node("n1").state is S.IN_SERVICE


def test_two_symptoms_are_one_incident(clock):
    fleet, _ = make_fleet(clock)
    in_service(fleet)
    for i, (fault, code) in enumerate([("xid", 48), ("ecc_uncorrectable", None), ("xid", 95)]):
        fleet.report_fault("n1", f"f{i}", fault, code)
    fleet.repair("n1")
    assert fleet.node("n1").state is S.REPAIR


def test_state_survives_restart(clock, tmp_path):
    fleet, _ = make_fleet(clock, store=tmp_path / "fleet.json")
    in_service(fleet)
    fleet.report_fault("n1", "f1", "xid", 79, simulated=True)
    again, _ = make_fleet(clock, store=tmp_path / "fleet.json")
    assert again.node("n1").state is S.DRAINING
    assert again.node("n1").history == fleet.node("n1").history
    assert again.report_fault("n1", "f1", "xid", 79)["duplicate"]


def test_every_burn_in_is_fenced_from_the_scheduler(clock):
    fleet, drivers = make_fleet(clock)
    in_service(fleet)
    fleet.report_fault("n1", "f1", "xid", 79)
    fix(fleet)
    assert drivers["n1"].calls.count("burn_in") == 2
    assert drivers["n1"].unfenced_burn_ins == 0 and drivers["n1"].fenced is False


@pytest.mark.parametrize("problem,error", [("fence", SideEffectFailed), ("jobs", InvalidTransition)])
def test_no_burn_in_if_the_node_cannot_be_fenced(clock, problem, error):
    fleet, _ = make_fleet(clock)
    fleet.register("n1")
    driver = fleet.driver("n1")
    driver.fail, driver.jobs = ({"fence"}, False) if problem == "fence" else (set(), True)
    with pytest.raises(error):
        fleet.burn_in("n1")
    assert "burn_in" not in driver.calls and fleet.node("n1").state is S.NEW


# --- mass-event guardrail ---

def many(clock, n=5, limit=2):
    fleet, drivers = make_fleet(clock, max_out=limit)
    for i in range(n):
        in_service(fleet, f"sim{i}", simulated=True)
    return fleet, drivers


def strike(fleet, i, tag="a"):
    return fleet.report_fault(f"sim{i}", f"{tag}{i}", "xid", 79, simulated=True)


def test_guardrail_holds_the_n_plus_first(clock):
    fleet, drivers = many(clock)
    assert [strike(fleet, i)["held"] for i in range(3)] == [False, False, True]
    assert fleet.node("sim2").state is S.IN_SERVICE
    assert "drain" not in drivers["sim2"].calls
    assert fleet.guardrail() == {"limit": 2, "tripped": True, "held": ["sim2"]}


def test_guardrail_is_sticky_until_a_human_rearms(clock):
    fleet, _ = many(clock)
    for i in range(3):
        strike(fleet, i)
    fix(fleet, "sim0")
    fix(fleet, "sim1")  # nothing is out any more
    assert strike(fleet, 3)["held"] is True
    with pytest.raises(GuardrailError):
        fleet.reset_guardrail("lab-operator")  # held nodes still waiting
    fleet.approve("sim2", "lab-operator")
    fleet.approve("sim3", "lab-operator")
    assert "lab-operator" in fleet.node("sim2").history[-1]["reason"]
    fleet.reset_guardrail("lab-operator")
    assert fleet.guardrail() == {"limit": 2, "tripped": False, "held": []}


@pytest.mark.parametrize("operator", ["", "   "])
def test_human_actions_need_a_name(clock, operator):
    fleet, _ = many(clock)
    for i in range(3):
        strike(fleet, i)
    with pytest.raises(GuardrailError):
        fleet.approve("sim2", operator)
    with pytest.raises(GuardrailError):
        fleet.reset_guardrail(operator)


def test_retry_of_a_held_fault_still_says_held(clock):
    fleet, _ = many(clock)
    for i in range(3):
        strike(fleet, i)
    assert strike(fleet, 2)["held"] is True
