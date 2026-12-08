"""SPEC §11.3."""
import pytest
from fastapi.testclient import TestClient
from fleet_helpers import make_fleet

from gnl.service import create_app


@pytest.fixture
def api(clock):
    fleet, drivers = make_fleet(clock, max_out=1)
    return TestClient(create_app(fleet)), drivers


def bring_up(client, node_id="n1", simulated=False):
    assert client.post("/nodes", json={"node_id": node_id, "simulated": simulated}).status_code == 200
    assert client.post(f"/nodes/{node_id}/burn-in").json()["state"] == "HEALTHY"
    assert client.post(f"/nodes/{node_id}/activate").json()["state"] == "IN_SERVICE"


def fault(client, node_id="n1", fault_id="f1"):
    body = {"fault_id": fault_id, "fault": "xid", "code": 79, "simulated": True}
    return client.post(f"/nodes/{node_id}/faults", json=body)


def test_loop_over_http(api):
    client, _ = api
    bring_up(client)
    r = fault(client).json()
    assert (r["action"], r["state"], r["held"]) == ("drain", "DRAINING", False)
    assert client.post("/nodes/n1/repair").json()["state"] == "REPAIR"
    assert client.post("/nodes/n1/burn-in").json()["state"] == "HEALTHY"
    assert client.post("/nodes/n1/activate").json()["state"] == "IN_SERVICE"
    node = client.get("/nodes/n1").json()
    assert len(node["history"]) == 8 and "SIMULATED" in node["faults"][0]["label"]


def test_invalid_is_409_and_unknown_is_404(api):
    client, _ = api
    bring_up(client)
    assert client.post("/nodes/n1/repair").status_code == 409
    assert client.get("/nodes/nope").status_code == 404
    assert client.post("/nodes", json={"node_id": "n1", "simulated": True}).status_code == 409
    assert client.post("/nodes/n1/faults", json={"fault_id": "z", "fault": "nonsense"}).status_code == 422


def test_failed_side_effect_is_502(api):
    client, drivers = api
    bring_up(client)
    drivers["n1"].fail = {"drain"}
    assert fault(client).status_code == 502
    assert client.get("/nodes/n1").json()["state"] == "IN_SERVICE"


def test_no_set_any_state_endpoint(api):
    client, _ = api
    paths = client.get("/openapi.json").json()["paths"]
    assert not any("transition" in p or "state" in p for p in paths)


def test_guardrail_endpoints(api):
    client, _ = api
    for n in ("sim0", "sim1"):
        bring_up(client, n, simulated=True)
    assert fault(client, "sim0", "a").json()["held"] is False
    assert fault(client, "sim1", "b").json()["held"] is True
    assert client.get("/guardrail").json()["tripped"] is True
    assert client.post("/guardrail/reset", json={"operator": "lab-operator"}).status_code == 409
    assert client.post("/guardrail/approve/sim1", json={"operator": "lab-operator"}).json()["state"] == "DRAINING"
    assert client.post("/guardrail/reset", json={"operator": "lab-operator"}).json()["tripped"] is False
