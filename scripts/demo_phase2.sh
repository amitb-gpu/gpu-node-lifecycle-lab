#!/usr/bin/env bash
# Phase 2: lifecycle service + emulated Redfish BMC driving the real Slurm node,
# then the mass-event guardrail on a SIMULATED inventory. Takes about 2-3 minutes.
set -euo pipefail
source "$(dirname "$0")/lib.sh"
ensure_env
ensure_cluster
mkdir -p "$REPO/results"
BMC_PORT=${BMC_PORT:-8098}
API_PORT=${API_PORT:-8099}
API="http://127.0.0.1:$API_PORT"
SYSTEM=11111111-2222-3333-4444-555555555555
PIDS=()

cleanup() {
  rm -f "$GNL_STATE_DIR/lifecycle.url"
  py -m gnl.inject clear --all >/dev/null 2>&1 || true
  for pid in "${PIDS[@]}"; do kill "$pid" 2>/dev/null || true; done
  wait "${PIDS[@]}" 2>/dev/null || true
}
trap cleanup EXIT

api() {  # METHOD path [json body] -> prints the JSON reply
  curl -sS --fail-with-body -X "$1" "$API$2" -H 'Content-Type: application/json' ${3:+-d "$3"}
}
field() { python -c "import json,sys; print(json.load(sys.stdin)$1)"; }
state_of() { api GET "/nodes/$1" | field '["state"]'; }

wait_up() {  # url
  for _ in $(seq 100); do curl -sf "$1" >/dev/null && return; sleep 0.2; done
  die "nothing answering at $1"
}

start_services() {
  rm -rf "$GNL_STATE_DIR"/{fleet.json,bmc}
  curl -sf "$API/nodes" >/dev/null 2>&1 && die "port $API_PORT is already in use"
  curl -sf "http://127.0.0.1:$BMC_PORT/redfish/v1" >/dev/null 2>&1 && die "port $BMC_PORT is already in use"
  "$GNL_PYTHON" -m gnl.redfish "$GNL_STATE_DIR/bmc" "$BMC_PORT" >"$GNL_STATE_DIR/log/bmc.log" 2>&1 &
  PIDS+=($!)
  wait_up "http://127.0.0.1:$BMC_PORT/redfish/v1"
  "$GNL_PYTHON" -m gnl.service --port "$API_PORT" --bmc-url "http://127.0.0.1:$BMC_PORT" \
    --bmc-system "$SYSTEM" --max-out 2 --burn-seconds 20 >"$GNL_STATE_DIR/log/service.log" 2>&1 &
  PIDS+=($!)
  wait_up "$API/nodes"
}

demo() {
  step "0. Lab reset; emulated BMC and lifecycle service started"
  echo "health check now reports to $(cat "$GNL_STATE_DIR/lifecycle.url")"

  step "1. Enroll the real node: NEW -> BURN_IN (real GPU) -> HEALTHY -> IN_SERVICE"
  api POST /nodes '{"node_id":"gpunode01"}' | field '["state"]'
  api POST /nodes/gpunode01/burn-in | field '["history"][-1]["reason"]'
  echo "Slurm keeps the node fenced until activation:"
  show sinfo -N -o '%N %T %E'
  api POST /nodes/gpunode01/activate | field '["state"]'
  wait_node idle 30

  step "2. What the emulated BMC says over Redfish"
  curl -sS "http://127.0.0.1:$BMC_PORT/redfish/v1/Systems/$SYSTEM" \
    | python -c 'import json,sys; d=json.load(sys.stdin); print({k: d.get(k) for k in ("Id","Name","PowerState")})'

  step "3. Inject SIMULATED XID 79; Slurm's health check reports it to the service"
  show py -m gnl.inject inject xid --code 79
  wait_node drained 60
  echo "lifecycle state: $(state_of gpunode01)"
  show sinfo -N -o '%N %T %E'

  step "4. Repair: power-cycle through the Redfish API"
  api POST /nodes/gpunode01/repair | python -c \
    'import json,sys; d=json.load(sys.stdin); print(d["state"], d["last_repair"])'
  echo "The power cycle does not fix a simulated fault; the script clears it:"
  show py -m gnl.inject clear --all

  step "5. Burn-in, then return to service"
  api POST /nodes/gpunode01/burn-in | field '["history"][-1]["reason"]'
  api POST /nodes/gpunode01/activate | field '["state"]'
  wait_node idle 30
  show sinfo -N -o '%N %T %G'
  local j; j=$(submit 5); wait_job "$j" COMPLETED 90
  cat "$GNL_STATE_DIR/jobs/$j.out"

  step "6. Retrying is safe, skipping steps is not"
  echo "activate again -> $(api POST /nodes/gpunode01/activate | field '["state"]')"
  echo "repair a healthy node -> HTTP $(curl -s -o /dev/null -w '%{http_code}' -X POST "$API/nodes/gpunode01/repair")"

  step "7. Guardrail on a SIMULATED inventory (state machine only, no hardware), limit N=2"
  for i in 1 2 3 4 5; do
    api POST /nodes "{\"node_id\":\"sim-node-0$i\",\"simulated\":true}" >/dev/null
    api POST "/nodes/sim-node-0$i/burn-in" >/dev/null
    api POST "/nodes/sim-node-0$i/activate" >/dev/null
  done
  for i in 1 2 3 4; do
    echo "SIMULATED XID 79 on sim-node-0$i -> $(api POST "/nodes/sim-node-0$i/faults" \
      "{\"fault_id\":\"mass-$i\",\"fault\":\"xid\",\"code\":79,\"simulated\":true}")"
  done
  echo "guardrail: $(api GET /guardrail)"
  echo "re-arm while nodes are held -> HTTP $(curl -s -o /dev/null -w '%{http_code}' -X POST \
    "$API/guardrail/reset" -H 'Content-Type: application/json' -d '{"operator":"lab-operator"}')"
  for n in sim-node-03 sim-node-04; do
    echo "human approves $n -> $(api POST "/guardrail/approve/$n" '{"operator":"lab-operator"}' | field '["state"]')"
  done
  echo "guardrail after re-arm: $(api POST /guardrail/reset '{"operator":"lab-operator"}')"

  step "8. Repeat offender (SIMULATED node): third incident in 30 days retires it"
  api POST /nodes '{"node_id":"sim-flaky","simulated":true}' >/dev/null
  api POST /nodes/sim-flaky/burn-in >/dev/null
  api POST /nodes/sim-flaky/activate >/dev/null
  for n in sim-node-01 sim-node-02 sim-node-03 sim-node-04; do
    api POST "/nodes/$n/repair" >/dev/null
    api POST "/nodes/$n/burn-in" >/dev/null
    api POST "/nodes/$n/activate" >/dev/null
  done
  for i in 1 2 3; do
    api POST /nodes/sim-flaky/faults \
      "{\"fault_id\":\"flaky-$i\",\"fault\":\"xid\",\"code\":48,\"simulated\":true}" >/dev/null
    api POST /nodes/sim-flaky/repair >/dev/null
    echo "incident $i -> after repair: $(state_of sim-flaky)"
    [[ $i == 3 ]] && break
    api POST /nodes/sim-flaky/burn-in >/dev/null
    api POST /nodes/sim-flaky/activate >/dev/null
  done
  [[ "$(state_of sim-flaky)" == RETIRED ]] || die "repeat offender not retired"

  step "9. Full history of the real node"
  api GET /nodes/gpunode01 | python -c '
import json, sys
for h in json.load(sys.stdin)["history"]:
    print("{} {:>10} -> {:<10} {}".format(h["at"][11:19], h["from"], h["to"], h["reason"]))'

  step "10. Event timeline"
  py -m gnl.report
  echo
  echo "PHASE 2 DEMO PASSED"
}

# Started here, not inside the pipeline below, so the EXIT trap knows their PIDs.
reset_lab
start_services
echo "$API" > "$GNL_STATE_DIR/lifecycle.url"
demo 2>&1 | scrub | tee "$REPO/results/demo_phase2_output.txt"
scrub < "$PREFIX/state/events.csv" > "$REPO/results/events_phase2.csv"
scrub < "$PREFIX/state/fleet.json" > "$REPO/results/fleet_history.json"
