from gnl.lifecycle import Fleet, State


class FakeDriver:
    def __init__(self):
        self.calls, self.fail, self.jobs, self.burn_ok = [], set(), False, True
        self.fenced, self.unfenced_burn_ins = False, 0

    def fence(self):
        if "fence" in self.fail:
            raise RuntimeError("fence failed")
        self.fenced = True

    def _do(self, name):
        if name in self.fail:
            raise RuntimeError(f"{name} failed")
        self.calls.append(name)

    def drain(self, reason):
        self._do("drain")

    def resume(self):
        self._do("resume")
        self.fenced = False

    def jobs_running(self):
        return self.jobs

    def power_cycle(self):
        self._do("power_cycle")
        return {"PowerState": "On"}

    def burn_in(self):
        self._do("burn_in")
        self.unfenced_burn_ins += not self.fenced
        return self.burn_ok, "ok" if self.burn_ok else "memory: mismatch"


def make_fleet(clock, **kw):
    drivers = {}
    fleet = Fleet(lambda node_id, simulated: drivers.setdefault(node_id, FakeDriver()), now=clock, **kw)
    return fleet, drivers


def in_service(fleet, node_id="n1", simulated=False):
    fleet.register(node_id, simulated=simulated)
    fleet.burn_in(node_id)
    fleet.activate(node_id)
    assert fleet.node(node_id).state is State.IN_SERVICE


def fix(fleet, node_id="n1"):
    fleet.repair(node_id)
    fleet.burn_in(node_id)
    fleet.activate(node_id)
