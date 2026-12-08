"""Where the lab keeps its state."""
import os
from pathlib import Path


def state_dir() -> Path:
    default = Path.home() / ".local/share/gpu-node-lab/state"
    return Path(os.environ.get("GNL_STATE_DIR", default))


def node_name() -> str:
    return os.environ.get("GNL_NODE", "gpunode01")
