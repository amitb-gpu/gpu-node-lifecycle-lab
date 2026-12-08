"""Real Slurm, real GPU. Run with: pytest -m slurm  (after scripts/slurm.sh start)."""
import os
import subprocess
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.slurm

STATE = Path(os.environ.get("GNL_PREFIX", Path.home() / ".local/share/gpu-node-lab")) / "state"


def lab(command: str) -> str:
    return subprocess.run(
        ["bash", "-c", f'source "{STATE}/env.sh" && {command}'],
        check=True, capture_output=True, text=True, timeout=400).stdout


def sinfo() -> str:
    return lab('sinfo -h -N -n "$GNL_NODE" -o %T').strip()


def wait_for(predicate, seconds):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(2)
    return False


def test_inject_drain_clear_burnin_resume():
    lab('"$GNL_PYTHON" -m gnl.inject clear --all')
    assert sinfo() == "idle", "integration test needs an idle node"
    try:
        lab('"$GNL_PYTHON" -m gnl.inject inject xid --code 79')
        # Slurm's own HealthCheckProgram must notice; nothing here runs it.
        assert wait_for(lambda: sinfo() == "drained", 75), sinfo()
        assert "SIMULATED xid=79" in lab('sinfo -h -N -n "$GNL_NODE" -o %E')
        lab('"$GNL_PYTHON" -m gnl.inject clear --all')
        time.sleep(35)
        assert sinfo() == "drained", "clearing the fault alone must not resume"
        lab('"$GNL_PYTHON" -m gnl.burn_in --resume --seconds 10 --mem-mb 512')
        assert wait_for(lambda: sinfo() == "idle", 20), sinfo()
    finally:
        lab('"$GNL_PYTHON" -m gnl.inject clear --all')
