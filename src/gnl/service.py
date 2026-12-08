"""FastAPI front end for the lifecycle (SPEC §11.3). Lab only: no authentication."""
import argparse

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from gnl import config, rules
from gnl.lifecycle import Fleet, GuardrailError, InvalidTransition, SideEffectFailed, UnknownNode


class Register(BaseModel):
    node_id: str
    simulated: bool = False


class FaultReport(BaseModel):
    fault_id: str
    fault: str
    code: int | None = None
    simulated: bool = False


class Operator(BaseModel):
    operator: str


def create_app(fleet: Fleet) -> FastAPI:
    app = FastAPI(title="GPU node lifecycle lab")

    for error, status in [(InvalidTransition, 409), (GuardrailError, 409),
                          (SideEffectFailed, 502), (UnknownNode, 404)]:
        def handler(request, exc, status=status):
            return JSONResponse({"detail": str(exc)}, status_code=status)

        app.add_exception_handler(error, handler)

    @app.post("/nodes")
    def register(body: Register):
        try:
            return fleet.register(body.node_id, body.simulated).to_dict()
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/nodes")
    def nodes():
        return [n.to_dict() for n in fleet.nodes()]

    @app.get("/nodes/{node_id}")
    def node(node_id: str):
        return fleet.node(node_id).to_dict()

    @app.post("/nodes/{node_id}/faults")
    def fault(node_id: str, body: FaultReport):
        try:
            rules.action_for(body.fault, body.code)
        except KeyError as exc:
            raise HTTPException(422, f"unknown fault {body.fault!r}") from exc
        return fleet.report_fault(node_id, body.fault_id, body.fault, body.code, body.simulated)

    @app.post("/nodes/{node_id}/repair")
    def repair(node_id: str):
        return fleet.repair(node_id).to_dict()

    @app.post("/nodes/{node_id}/burn-in")
    def burn_in(node_id: str):
        return fleet.burn_in(node_id).to_dict()

    @app.post("/nodes/{node_id}/activate")
    def activate(node_id: str):
        return fleet.activate(node_id).to_dict()

    @app.get("/guardrail")
    def guardrail():
        return fleet.guardrail()

    @app.post("/guardrail/approve/{node_id}")
    def approve(node_id: str, body: Operator):
        return fleet.approve(node_id, body.operator).to_dict()

    @app.post("/guardrail/reset")
    def reset(body: Operator):
        return fleet.reset_guardrail(body.operator)

    return app


def main(argv=None) -> None:
    import uvicorn

    from gnl.drivers import factory

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8099)
    ap.add_argument("--bmc-url", required=True)
    ap.add_argument("--bmc-system", required=True)
    ap.add_argument("--max-out", type=int, default=2, help="guardrail limit N")
    ap.add_argument("--burn-seconds", type=float, default=60)
    ap.add_argument("--store", default=config.state_dir() / "fleet.json")
    args = ap.parse_args(argv)
    fleet = Fleet(factory(args.bmc_url, args.bmc_system, args.burn_seconds),
                  max_out=args.max_out, store=args.store)
    uvicorn.run(create_app(fleet), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
