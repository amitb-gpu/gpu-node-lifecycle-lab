"""faults.json: deterministic fault injection (SPEC §5)."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from gnl.findings import Finding

FAULT_TYPES = ("xid", "ecc_uncorrectable", "gpu_missing", "over_temp", "slow_gpu")


def _validate(kind: str, code) -> None:
    if kind not in FAULT_TYPES:
        raise ValueError(f"unknown fault type {kind!r}; choose from {', '.join(FAULT_TYPES)}")
    if kind == "xid" and not isinstance(code, int):
        raise ValueError("xid needs --code")
    if kind != "xid" and code is not None:
        raise ValueError(f"{kind} does not take --code")


def _read(path: Path) -> list[dict]:
    """Entries in the file. Raises ValueError if it is not what we wrote."""
    if not path.exists():
        return []
    data = json.loads(path.read_text())
    if not isinstance(data, dict) or not isinstance(data.get("faults"), list):
        raise ValueError("expected an object with a 'faults' list")
    for entry in data["faults"]:
        if not isinstance(entry, dict):
            raise ValueError("each fault must be an object")
        _validate(entry.get("type"), entry.get("code"))
    return data["faults"]


def _write(path: Path, entries: list[dict]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"faults": entries}, indent=2) + "\n")
    os.replace(tmp, path)


def load(path: Path) -> list[Finding]:
    try:
        entries = _read(Path(path))
    except (ValueError, OSError) as exc:
        return [Finding("check_error", detail=f"cannot use {Path(path).name}: {exc}")]
    return [Finding(e["type"], e.get("code"), simulated=True, since=e.get("injected_at", ""))
            for e in entries]


def inject(path: Path, kind: str, code: int | None = None) -> bool:
    _validate(kind, code)
    entries = _read(Path(path))
    if any(e["type"] == kind and e.get("code") == code for e in entries):
        return False
    entry = {"type": kind, "injected_at": datetime.now(timezone.utc).isoformat()}
    if code is not None:
        entry["code"] = code
    _write(Path(path), entries + [entry])
    return True


def clear(path: Path, kind: str | None = None, code: int | None = None, everything: bool = False) -> bool:
    path = Path(path)
    if everything:
        had = path.exists() and bool(load(path))
        _write(path, [])
        return had
    entries = _read(path)
    keep = [e for e in entries
            if not (e["type"] == kind and (code is None or e.get("code") == code))]
    if len(keep) == len(entries):
        return False
    _write(path, keep)
    return True
