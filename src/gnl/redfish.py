"""Redfish client, plus a helper that runs the sushy-tools BMC emulator (SPEC §11.1)."""
import json
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SYSTEM_ID = "11111111-2222-3333-4444-555555555555"


class RedfishError(Exception):
    pass


class Client:
    def __init__(self, base_url: str, system_id: str):
        self.base_url, self.system_id = base_url.rstrip("/"), system_id

    def _call(self, path: str, body: dict | None = None) -> dict:
        request = urllib.request.Request(
            self.base_url + path, None if body is None else json.dumps(body).encode(),
            {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                text = response.read()
        except (urllib.error.URLError, OSError) as exc:
            raise RedfishError(f"{path}: {exc}") from exc
        return json.loads(text) if text.strip() else {}

    def info(self) -> dict:
        return self._call(f"/redfish/v1/Systems/{self.system_id}")

    def power_state(self) -> str:
        return self.info()["PowerState"]

    def reset(self, reset_type: str) -> None:
        self._call(f"/redfish/v1/Systems/{self.system_id}/Actions/ComputerSystem.Reset",
                   {"ResetType": reset_type})

    def _wait(self, wanted: str, timeout: float) -> str:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.power_state() == wanted:
                return wanted
            time.sleep(0.5)
        raise RedfishError(f"PowerState did not reach {wanted} within {timeout:.0f}s")

    def power_cycle(self, timeout: float = 60) -> dict:
        info = self.info()
        began = time.monotonic()
        self.reset("ForceOff")
        observed = [self._wait("Off", timeout)]
        self.reset("On")
        observed.append(self._wait("On", timeout))
        return {"name": info.get("Name"), "observed": observed,
                "seconds": round(time.monotonic() - began, 1)}


class Emulator:
    """sushy-emulator with its fake driver, on 127.0.0.1. Stands in for a BMC."""

    system_id = SYSTEM_ID

    def __init__(self, work_dir: Path, port: int | None = None):
        self.work_dir = Path(work_dir)
        if port is None:
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
        self.port, self.url = port, f"http://127.0.0.1:{port}"
        self.process = None

    def __enter__(self):
        self.work_dir.mkdir(parents=True, exist_ok=True)
        conf = self.work_dir / "sushy.conf"
        system = {"uuid": SYSTEM_ID, "name": "gpunode01-emulated-bmc", "power_state": "On",
                  "external_notifier": False, "nics": [{"mac": "02:00:00:00:00:01", "ip": "127.0.0.1"}]}
        conf.write_text(f"SUSHY_EMULATOR_FAKE_SYSTEMS = [{system!r}]\n"
                        f"SUSHY_EMULATOR_STATE_DIR = {str(self.work_dir)!r}\n")
        program = shutil.which("sushy-emulator") or str(Path(sys.executable).parent / "sushy-emulator")
        with open(self.work_dir / "sushy.log", "w") as log:
            self.process = subprocess.Popen(
                [program, "--fake", "-i", "127.0.0.1", "-p", str(self.port), "--config", str(conf)],
                stdout=log, stderr=subprocess.STDOUT)
        client = Client(self.url, SYSTEM_ID)
        for _ in range(100):
            try:
                client.info()
                return self
            except RedfishError:
                if self.process.poll() is not None:
                    break
                time.sleep(0.2)
        self.__exit__()
        raise RedfishError(f"emulator did not start; see {self.work_dir / 'sushy.log'}")

    def __exit__(self, *exc):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=10)


def main() -> None:
    """Run the emulator in the foreground: python -m gnl.redfish <work_dir> <port>"""
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # so the child is stopped too
    with Emulator(Path(sys.argv[1]), int(sys.argv[2])) as emulator:
        print(f"emulated BMC at {emulator.url}, system {emulator.system_id}", flush=True)
        emulator.process.wait()


if __name__ == "__main__":
    main()
