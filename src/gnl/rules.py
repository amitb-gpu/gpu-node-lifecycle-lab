"""The rules table (SPEC §4): the only place that turns a fault into an action.

Lab policy for review, not NVIDIA's official guidance.
"""
DRAIN, WARN, IGNORE = "drain", "warn", "ignore"

# (fault, xid code or None) -> (action, meaning)
RULES = {
    ("gpu_missing", None): (DRAIN, "GPU not visible"),
    ("over_temp", None): (DRAIN, "temperature at or above 90 C"),
    ("high_temp", None): (WARN, "temperature 85-89 C"),
    ("ecc_uncorrectable", None): (DRAIN, "uncorrectable ECC errors"),
    ("retired_pages_pending", None): (DRAIN, "page retirement pending reset"),
    ("row_remap_failed", None): (DRAIN, "row remap failed"),
    ("row_remap_pending", None): (DRAIN, "row remap pending reset"),
    ("slow_gpu", None): (DRAIN, "throughput below floor"),
    ("check_error", None): (WARN, "a health source could not be evaluated"),
    ("xid", 48): (DRAIN, "double-bit ECC error"),
    ("xid", 74): (DRAIN, "NVLink error"),
    ("xid", 79): (DRAIN, "GPU has fallen off the bus"),
    ("xid", 95): (DRAIN, "uncontained ECC error"),
    ("xid", 119): (DRAIN, "GSP RPC timeout"),
    ("xid", 63): (WARN, "row remap or page retirement recorded"),
    ("xid", 94): (WARN, "contained ECC error"),
    ("xid", 13): (IGNORE, "graphics engine exception, usually the application"),
    ("xid", 31): (IGNORE, "GPU memory page fault, usually the application"),
    ("xid", 43): (IGNORE, "GPU stopped processing a channel"),
    ("xid", 45): (IGNORE, "preemptive channel cleanup"),
}
UNLISTED_XID = (WARN, "XID not in the rules table")
SEVERITY = {IGNORE: 0, WARN: 1, DRAIN: 2}


def _row(fault: str, code: int | None):
    if fault == "xid":
        return RULES.get((fault, code), UNLISTED_XID)
    return RULES[(fault, None)]  # unknown fault name is a bug: KeyError


def action_for(fault: str, code: int | None = None) -> str:
    return _row(fault, code)[0]


def meaning(fault: str, code: int | None = None) -> str:
    return _row(fault, code)[1]


def overall(findings) -> str | None:
    """The most severe action across findings, or None if there are none."""
    actions = [action_for(f.fault, f.code) for f in findings]
    return max(actions, key=SEVERITY.__getitem__) if actions else None
