#!/usr/bin/env bash
# Phase 1 end to end on real Slurm and a real GPU:
# healthy -> XID 79 (SIMULATED) -> drain -> repair -> burn-in -> resume.
# Output is saved to results/. Takes about 3-4 minutes.
set -euo pipefail
source "$(dirname "$0")/lib.sh"
ensure_env
ensure_cluster
mkdir -p "$REPO/results"

demo() {
  step "0. Reset: no faults, node in service"
  reset_lab
  echo "$(sinfo -V), $(nvidia-smi --query-gpu=name,driver_version --format=csv,noheader), kernel $(uname -r)"

  step "1. Healthy node. Slurm runs the health check itself every 30 s"
  local end=$((SECONDS + 45))
  until grep -q 'health:' "$GNL_STATE_DIR/log/health_check.log"; do
    ((SECONDS < end)) || die "Slurm did not run the health check"; sleep 1
  done
  tail -1 "$GNL_STATE_DIR/log/health_check.log"
  show sinfo -N -o '%N %T %G %E'

  step "2. A GPU job runs normally"
  local j1; j1=$(submit 5); echo "submitted job $j1"
  wait_job "$j1" COMPLETED 90
  cat "$GNL_STATE_DIR/jobs/$j1.out"

  step "3. A longer job is running when the fault hits"
  local j2; j2=$(submit 60); echo "submitted job $j2"
  wait_job "$j2" RUNNING 30
  show squeue -o '%i %j %T %r'

  step "4. Inject SIMULATED XID 79 (nothing is wrong with the hardware)"
  show py -m gnl.inject inject xid --code 79
  echo "waiting for Slurm's health check to notice..."
  wait_node draining 60
  show sinfo -N -o '%N %T %E'
  echo "The running job is NOT killed:"
  show squeue -o '%i %j %T %r'

  step "5. New work is refused while the node drains"
  local j3; j3=$(submit 5); echo "submitted job $j3"
  sleep 3
  show squeue -o '%i %j %T %r'

  step "6. The running job finishes; the node becomes drained"
  wait_job "$j2" COMPLETED 120
  cat "$GNL_STATE_DIR/jobs/$j2.out"
  wait_node drained 30
  show sinfo -N -o '%N %T %E'
  [[ "$(job_state "$j3")" == PENDING ]] || die "job $j3 should still be waiting"

  step "7. Try to return to service BEFORE repairing: must be refused"
  show py -m gnl.burn_in --resume --seconds 10 --mem-mb 512 && die "resumed a faulty node"
  [[ "$(node_state)" == drained ]] || die "node left drained state"

  step "8. 'Repair' (clear the simulated fault). Clearing alone does not resume"
  show py -m gnl.inject clear --all
  sleep 32
  show sinfo -N -o '%N %T %E'
  [[ "$(node_state)" == drained ]] || die "node resumed without burn-in"

  step "9. Burn-in, then resume"
  show py -m gnl.burn_in --resume
  wait_node idle 30
  show sinfo -N -o '%N %T %G'

  step "10. The waiting job now runs"
  wait_job "$j3" COMPLETED 90
  cat "$GNL_STATE_DIR/jobs/$j3.out"

  step "11. Timeline"
  py -m gnl.report
  echo
  echo "DEMO PASSED"
}

demo 2>&1 | scrub | tee "$REPO/results/demo_output.txt"
scrub < "$PREFIX/state/events.csv" > "$REPO/results/events.csv"
scrub < "$PREFIX/state/log/health_check.log" > "$REPO/results/health_check.txt"
