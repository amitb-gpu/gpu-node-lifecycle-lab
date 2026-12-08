# Shared by the demo scripts. Source from a script that has set -euo pipefail.
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PREFIX="${GNL_PREFIX:-$HOME/.local/share/gpu-node-lab}"

ensure_env() {
  if ! python -c 'import gnl' 2>/dev/null; then
    source "$(conda info --base)/etc/profile.d/conda.sh"
    set +u; conda activate gpu-node-lab; set -u
  fi
}

ensure_cluster() {
  [[ -f "$PREFIX/state/env.sh" ]] || "$REPO/scripts/setup_slurm.sh"
  source "$PREFIX/state/env.sh"
  "$REPO/scripts/slurm.sh" start >/dev/null
}

py() { "$GNL_PYTHON" "$@"; }
node_state() { sinfo -h -N -n "$GNL_NODE" -o %T; }
job_state() { scontrol show job "$1" | grep -oE 'JobState=[A-Z]+' | cut -d= -f2; }
submit() { sbatch --parsable -o "$GNL_STATE_DIR/jobs/%j.out" "$REPO/jobs/gpu_test.sbatch" "$1"; }
step() { printf '\n=== [%s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }
show() { printf '$ %s\n' "$*"; "$@"; }
die() { echo "DEMO FAILED: $*" >&2; exit 1; }

wait_node() {  # state, timeout seconds
  local end=$((SECONDS + $2))
  until [[ "$(node_state)" == "$1" ]]; do
    ((SECONDS < end)) || die "node is '$(node_state)', expected '$1'"
    sleep 1
  done
}

wait_job() {  # job id, state, timeout seconds
  local end=$((SECONDS + $3))
  until [[ "$(job_state "$1")" == "$2" ]]; do
    [[ "$(job_state "$1")" != FAILED ]] || die "job $1 failed: $(cat "$GNL_STATE_DIR/jobs/$1.out")"
    ((SECONDS < end)) || die "job $1 is $(job_state "$1"), expected $2"
    sleep 1
  done
}

# Start from a known state: no faults, node in service, fresh event log.
reset_lab() {
  rm -f "$GNL_STATE_DIR/lifecycle.url"
  py -m gnl.inject clear --all >/dev/null
  scancel --user="$(id -un)" 2>/dev/null || true
  if [[ "$(node_state)" != idle ]]; then
    local end=$((SECONDS + 60))
    until [[ "$(node_state)" =~ ^(idle|drained)$ ]]; do ((SECONDS < end)) || break; sleep 1; done
    [[ "$(node_state)" == idle ]] || scontrol update NodeName="$GNL_NODE" State=RESUME
    wait_node idle 60
  fi
  if [[ ! -f "$GNL_STATE_DIR/burn_in_baseline.json" ]]; then
    echo "calibrating burn-in baseline (first run only)"
    py -m gnl.burn_in --calibrate
  fi
  rm -f "$GNL_STATE_DIR"/{events.csv,health_state.json}
  : > "$GNL_STATE_DIR/log/health_check.log"
}

# Remove the home path, host name and user name from anything saved to results/.
scrub() {
  sed -u -e "s|$HOME|~|g" -e "s|\b$(hostname -s)\b|<host>|g" -e "s|\b$(id -un)@|<user>@|g"
}
