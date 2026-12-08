"""NVIDIA XID messages from the Linux kernel log."""
import platform
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

XID_LINE = re.compile(r"^\[\s*(\d+\.\d+)\][^\n]*?NVRM: Xid \([^)]*\): (\d+),[^\n]*", re.MULTILINE)


@dataclass
class KernelLog:
    status: str  # "ok", "unreadable", or "blind" (readable but cannot carry XIDs)
    text: str


def parse(text: str) -> list[tuple[float, int, str]]:
    return [(float(m.group(1)), int(m.group(2)), m.group(0)) for m in XID_LINE.finditer(text)]


def read_kernel_log() -> KernelLog:
    try:
        done = subprocess.run(["dmesg"], capture_output=True, text=True, errors="replace", timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return KernelLog("unreadable", "")
    if done.returncode != 0:
        return KernelLog("unreadable", "")
    # Under WSL2 the NVIDIA kernel driver runs in Windows, so XIDs never land here.
    wsl = "microsoft" in platform.release().lower()
    return KernelLog("blind" if wsl else "ok", done.stdout)


def boot_id() -> str:
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return ""


def kernel_now() -> float:
    """Seconds since boot, the clock dmesg timestamps use."""
    return float(Path("/proc/uptime").read_text().split()[0])
