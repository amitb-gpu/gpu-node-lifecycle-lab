"""Every injectable fault against the real GPU: rules action and burn-in outcome.

Reads real NVML and runs a short real burn-in per row; only the fault is
SIMULATED. Does not touch Slurm or the lab's faults.json.
"""
from gnl import burn_in, gpu, health_check, xid
from gnl.findings import Finding

CASES = [(None, None), ("xid", 79), ("xid", 48), ("xid", 63), ("xid", 13),
         ("ecc_uncorrectable", None), ("gpu_missing", None), ("over_temp", None), ("slow_gpu", None)]


def main() -> int:
    cfg = burn_in.Config(seconds=5, mem_mb=512)
    baseline = burn_in.load_baseline(cfg)
    if baseline is None:
        raise SystemExit("no baseline: run python -m gnl.burn_in --calibrate")
    print(f"burn-in 5 s, 512 MiB, baseline {baseline:.2f} TFLOP/s")
    print(f"{'injected (SIMULATED)':<24} {'health action':<14} {'burn-in':<8} {'TFLOP/s':>7}  failed phase")
    for fault, code in CASES:
        sim = [Finding(fault, code, simulated=True, since="matrix")] if fault else []
        health = health_check.evaluate(gpu.read_snapshot(), xid.read_kernel_log(), sim)
        result = burn_in.run(cfg, sim, baseline)
        name = "none (healthy)" if not fault else f"xid {code}" if code else fault
        failed = ", ".join(k for k, ok in result.phases.items() if not ok) or "-"
        tflops = f"{result.tflops:.2f}" if result.tflops else "-"
        print(f"{name:<24} {health.action or 'none':<14} "
              f"{'pass' if result.passed else 'FAIL':<8} {tflops:>7}  {failed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
