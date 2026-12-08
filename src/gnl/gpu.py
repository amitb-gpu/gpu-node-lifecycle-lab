"""Real GPU health through NVML. None means this GPU does not support the query."""
from dataclasses import dataclass, field


@dataclass
class GpuSnapshot:
    nvml_error: str | None
    device_count: int
    temperature_c: int | None
    ecc_uncorrectable: int | None
    retired_pending: bool | None
    remap_pending: bool | None
    remap_failed: bool | None
    errors: list[str] = field(default_factory=list)


def read_snapshot() -> GpuSnapshot:
    snap = GpuSnapshot(None, 0, None, None, None, None, None)
    try:
        import pynvml

        pynvml.nvmlInit()
    except Exception as exc:  # no library or no driver: the GPU is not usable
        snap.nvml_error = str(exc)
        return snap
    try:
        snap.device_count = pynvml.nvmlDeviceGetCount()
        if snap.device_count == 0:
            return snap
        handle = pynvml.nvmlDeviceGetHandleByIndex(0)

        def query(name, fn):
            try:
                return fn()
            except pynvml.NVMLError_NotSupported:
                return None
            except pynvml.NVMLError_GpuIsLost:
                snap.device_count = 0
            except pynvml.NVMLError as exc:
                snap.errors.append(f"{name}: {exc}")
            return None

        snap.temperature_c = query("temperature", lambda: pynvml.nvmlDeviceGetTemperature(
            handle, pynvml.NVML_TEMPERATURE_GPU))
        snap.ecc_uncorrectable = query("ecc", lambda: pynvml.nvmlDeviceGetTotalEccErrors(
            handle, pynvml.NVML_MEMORY_ERROR_TYPE_UNCORRECTED, pynvml.NVML_VOLATILE_ECC))
        pending = query("retired_pages", lambda: pynvml.nvmlDeviceGetRetiredPagesPendingStatus(handle))
        snap.retired_pending = None if pending is None else bool(pending)
        rows = query("row_remap", lambda: pynvml.nvmlDeviceGetRemappedRows(handle))
        if rows is not None:
            _, _, is_pending, failed = rows
            snap.remap_pending, snap.remap_failed = bool(is_pending), bool(failed)
    except pynvml.NVMLError as exc:
        snap.nvml_error = str(exc)
    finally:
        pynvml.nvmlShutdown()
    return snap


def read_temperature() -> int | None:
    return read_snapshot().temperature_c
