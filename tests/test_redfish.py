"""SPEC §11.1, against a real sushy-tools emulator started by the test."""
import shutil

import pytest

from gnl import redfish

pytestmark = [
    pytest.mark.redfish,
    pytest.mark.skipif(shutil.which("sushy-emulator") is None, reason="sushy-tools not installed"),
]


@pytest.fixture(scope="module")
def bmc(tmp_path_factory):
    with redfish.Emulator(tmp_path_factory.mktemp("bmc")) as emulator:
        yield redfish.Client(emulator.url, emulator.system_id)


def test_system_info(bmc):
    info = bmc.info()
    assert info["Id"] == bmc.system_id and info["PowerState"] in ("On", "Off")


def test_power_cycle_goes_off_then_on(bmc):
    result = bmc.power_cycle(timeout=40)
    assert result["observed"] == ["Off", "On"] and bmc.power_state() == "On"


def test_timeout_is_a_failure(bmc):
    with pytest.raises(redfish.RedfishError):
        bmc.power_cycle(timeout=0)


def test_unreachable_bmc():
    with pytest.raises(redfish.RedfishError):
        redfish.Client("http://127.0.0.1:1", "x").info()
