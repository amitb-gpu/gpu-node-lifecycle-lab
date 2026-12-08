#!/usr/bin/env bash
# Ask the real slurmd what it makes of each GPU config variant (slurmd -G).
# Does not touch the running cluster.
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PREFIX="${GNL_PREFIX:-$HOME/.local/share/gpu-node-lab}"
source "$PREFIX/state/env.sh"
W="$(mktemp -d)"; trap 'rm -rf "$W"' EXIT

probe() {  # label, gres.conf body ("-" means no gres.conf at all)
  mkdir -p "$W/$1"; cp "$GNL_STATE_DIR"/etc/{slurm.conf,cgroup.conf} "$W/$1/"
  [[ "$2" == "-" ]] || printf '%s\n' "$2" > "$W/$1/gres.conf"
  echo "=== $1 :: $2"
  SLURM_CONF="$W/$1/slurm.conf" timeout 20 "$PREFIX/root/usr/sbin/slurmd-wlm" -G -N "$GNL_NODE" 2>&1 \
    | sed -e 's/^\[[^]]*\] //' -e "s|$W|<tmp>|g" | head -4 || true
}
{
  echo "# $("$PREFIX/root/usr/sbin/slurmd-wlm" -V) on kernel $(uname -r), $(date -u +%FT%TZ)"
  echo "# /dev entries: $(ls /dev/dxg /dev/nvidia* 2>/dev/null | tr '\n' ' ')"
  probe count_only      "NodeName=$GNL_NODE Name=gpu Count=1"
  probe no_gres_conf    "-"
  probe file_nvidia0    "NodeName=$GNL_NODE Name=gpu File=/dev/nvidia0"
  probe autodetect_nvidia "AutoDetect=nvidia"
  probe autodetect_nvml   "AutoDetect=nvml"
  probe file_dxg        "NodeName=$GNL_NODE Name=gpu File=/dev/dxg Flags=nvidia_gpu_env"
} | tee "$REPO/results/gres_probe.txt"
