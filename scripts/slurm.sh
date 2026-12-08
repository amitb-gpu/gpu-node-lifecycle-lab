#!/usr/bin/env bash
# Start / stop / inspect the rootless single-node Slurm: slurm.sh {start|stop|status}
set -euo pipefail
PREFIX="${GNL_PREFIX:-$HOME/.local/share/gpu-node-lab}"
source "$PREFIX/state/env.sh"
S="$GNL_STATE_DIR"
SBIN="$GNL_PREFIX/root/usr/sbin"

alive() { [[ -f "$1" ]] && kill -0 "$(cat "$1")" 2>/dev/null; }

start() {
  alive "$S/run/munged.pid" || "$SBIN/munged" --force \
    --key-file="$S/munge/munge.key" --socket="$S/munge/munge.sock" \
    --pid-file="$S/run/munged.pid" --log-file="$S/log/munged.log" \
    --seed-file="$S/munge/munge.seed"
  alive "$S/run/slurmctld.pid" || "$SBIN/slurmctld-wlm"
  alive "$S/run/slurmd.pid" || "$SBIN/slurmd-wlm" -N "$GNL_NODE" -d "$SBIN/slurmstepd-wlm"
  for _ in $(seq 30); do
    state="$(sinfo -h -N -n "$GNL_NODE" -o %T 2>/dev/null || true)"
    [[ -n "$state" && "$state" != unknown* ]] && break
    sleep 1
  done
  if ! sinfo -h -N -n "$GNL_NODE" >/dev/null 2>&1; then
    echo "slurmctld did not come up; last log lines:" >&2
    tail -5 "$S/log/slurmctld.log" >&2
    return 1
  fi
  sinfo -N -o '%N %T %G %E'
}

stop() {
  for d in slurmd slurmctld munged; do
    if alive "$S/run/$d.pid"; then kill "$(cat "$S/run/$d.pid")"; fi
  done
  for d in slurmd slurmctld munged; do
    for _ in $(seq 20); do alive "$S/run/$d.pid" || break; sleep 0.5; done
  done
  echo stopped
}

case "${1:-status}" in
  start) start ;;
  stop) stop ;;
  status) for d in munged slurmctld slurmd; do alive "$S/run/$d.pid" && echo "$d up" || echo "$d down"; done
          sinfo -N -o '%N %T %G %E' ;;
  *) echo "usage: $0 {start|stop|status}" >&2; exit 2 ;;
esac
