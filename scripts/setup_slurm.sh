#!/usr/bin/env bash
# Install Slurm + MUNGE without root: unpack the distro's own packages into a
# private prefix and write the lab config. Safe to re-run.
# Run inside the project's conda env (its python is used by the health check).
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PREFIX="${GNL_PREFIX:-$HOME/.local/share/gpu-node-lab}"
STATE="$PREFIX/state"
ROOT="$PREFIX/root"
NODE="${GNL_NODE:-gpunode01}"
LIBDIR="$ROOT/usr/lib/x86_64-linux-gnu"
PYTHON="$(command -v python)"
python -c 'import gnl' 2>/dev/null || { echo "activate the project env and 'pip install -e .' first" >&2; exit 1; }

PKGS=(munge libmunge2 slurmctld slurmd slurm-client slurm-wlm-basic-plugins
      liblua5.1-0 libhttp-parser2.9 libb64-0d libjwt2 libevent-pthreads-2.1-7t64
      libhwloc15 libpmix2t64)

if [[ ! -x "$ROOT/usr/sbin/slurmctld-wlm" ]]; then
  mkdir -p "$PREFIX/debs" "$ROOT"
  (cd "$PREFIX/debs" && apt-get download "${PKGS[@]}")
  for deb in "$PREFIX"/debs/*.deb; do dpkg -x "$deb" "$ROOT"; done
  # slurmd starts HealthCheckProgram by re-executing itself with a clean
  # environment, so LD_LIBRARY_PATH is lost. Bake the library path in instead.
  for bin in "$ROOT"/usr/sbin/* "$ROOT"/usr/bin/*; do
    patchelf --force-rpath --set-rpath "$LIBDIR:$LIBDIR/slurm-wlm" "$bin" 2>/dev/null || true
  done
  rm -f "$LIBDIR"/slurm-wlm/mpi_pmix*.so   # no MPI here; only logs load errors
fi

umask 077
mkdir -p "$STATE"/{etc,munge,run,log,jobs} "$STATE"/slurm/{ctld,spool}
[[ -f "$STATE/munge/munge.key" ]] || head -c 128 /dev/urandom > "$STATE/munge/munge.key"
chmod 400 "$STATE/munge/munge.key"

HOST="$(hostname -s)"
TOPOLOGY="$("$ROOT/usr/sbin/slurmd-wlm" -C -f /dev/null 2>/dev/null | head -1 \
  | grep -oE '(CPUs|Boards|SocketsPerBoard|CoresPerSocket|ThreadsPerCore)=[0-9]+' | tr '\n' ' ' || true)"
[[ -n "$TOPOLOGY" ]] || TOPOLOGY="CPUs=$(nproc)"
MEM=$(( $(awk '/MemTotal/{print $2}' /proc/meminfo) / 1024 - 1024 ))

render() {
  sed -e "s|@HOST@|$HOST|g" -e "s|@USER@|$(id -un)|g" -e "s|@STATE@|$STATE|g" \
      -e "s|@NODE@|$NODE|g" -e "s|@PLUGINDIR@|$LIBDIR/slurm-wlm|g" \
      -e "s|@TOPOLOGY@|$TOPOLOGY|g" -e "s|@MEM@|$MEM|g" "$1"
}
for f in slurm.conf.template gres.conf cgroup.conf; do
  render "$REPO/slurm/$f" > "$STATE/etc/${f%.template}"
done

cat > "$STATE/env.sh" <<ENV
export GNL_REPO="$REPO"
export GNL_PREFIX="$PREFIX"
export GNL_STATE_DIR="$STATE"
export GNL_NODE="$NODE"
export GNL_PYTHON="$PYTHON"
export SLURM_CONF="$STATE/etc/slurm.conf"
export PATH="$ROOT/usr/bin:\$PATH"
ENV

# slurmd runs this with a bare environment, so the wrapper rebuilds it.
cat > "$STATE/healthcheck.sh" <<HC
#!/usr/bin/env bash
source "$STATE/env.sh"
[[ -f "$STATE/lifecycle.url" ]] && export GNL_LIFECYCLE_URL="\$(cat "$STATE/lifecycle.url")"
exec timeout 45 "$PYTHON" -m gnl.health_check >> "$STATE/log/health_check.log" 2>&1
HC
chmod 700 "$STATE/healthcheck.sh"
echo "Slurm installed in $PREFIX. Start it with: scripts/slurm.sh start"
