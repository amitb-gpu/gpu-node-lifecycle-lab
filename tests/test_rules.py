"""SPEC §4. The expected table is written out here, independently of the code."""
import pytest

from gnl import rules
from gnl.findings import Finding

EXPECTED = [
    ("gpu_missing", None, "drain"),
    ("over_temp", None, "drain"),
    ("high_temp", None, "warn"),
    ("ecc_uncorrectable", None, "drain"),
    ("retired_pages_pending", None, "drain"),
    ("row_remap_failed", None, "drain"),
    ("row_remap_pending", None, "drain"),
    ("slow_gpu", None, "drain"),
    ("check_error", None, "warn"),
    ("xid", 48, "drain"),
    ("xid", 74, "drain"),
    ("xid", 79, "drain"),
    ("xid", 95, "drain"),
    ("xid", 119, "drain"),
    ("xid", 63, "warn"),
    ("xid", 94, "warn"),
    ("xid", 13, "ignore"),
    ("xid", 31, "ignore"),
    ("xid", 43, "ignore"),
    ("xid", 45, "ignore"),
    ("xid", 9999, "warn"),
]


@pytest.mark.parametrize("fault,code,action", EXPECTED)
def test_every_row(fault, code, action):
    assert rules.action_for(fault, code) == action


def test_unknown_fault_name_raises():
    with pytest.raises(KeyError):
        rules.action_for("cosmic_ray")


@pytest.mark.parametrize("faults,expected", [
    ([], None),
    ([("xid", 13)], "ignore"),
    ([("xid", 13), ("xid", 63)], "warn"),
    ([("xid", 63), ("xid", 79), ("xid", 13)], "drain"),
])
def test_most_severe_wins(faults, expected):
    assert rules.overall([Finding(f, c) for f, c in faults]) == expected


def test_simulated_label():
    assert Finding("xid", 79, simulated=True).label.startswith("SIMULATED xid=79")
    assert "SIMULATED" not in Finding("xid", 79).label
    assert "fallen off the bus" in Finding("xid", 79).label
