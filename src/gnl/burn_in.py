"""Bounded stress and correctness check, and the gate back to service (SPEC §7-8)."""
import argparse
import json
import statistics
import time
from dataclasses import asdict, dataclass, field

from gnl import config, faults, gpu, health_check, rules, xid
from gnl.events import EventLog
from gnl.slurm import Slurm

MAX_SECONDS = 300
THROUGHPUT_FLOOR = 0.6
MEMORY_XIDS = (48, 95)
CHUNK_WORDS = 16 * 1024 * 1024  # 64 MiB of int32
PATTERNS = (0x00000000, -1, -0x55555556, 0x55555555)  # -1 = 0xFFFFFFFF, next = 0xAAAAAAAA


@dataclass
class Config:
    seconds: float = 60.0
    mem_mb: int = 2048
    matrix_size: int = 2048
    device: str = "cuda"

    def __post_init__(self):
        if not 0 < self.seconds <= MAX_SECONDS:
            raise ValueError(f"seconds must be in (0, {MAX_SECONDS}]")


@dataclass
class Result:
    passed: bool = True
    failures: list[str] = field(default_factory=list)
    phases: dict[str, bool] = field(default_factory=dict)
    tflops: float = 0.0
    matmuls: int = 0
    max_temp_c: int | None = None
    words_checked: int = 0
    seconds: float = 0.0

    def fail(self, phase: str, why: str) -> None:
        self.passed = False
        self.phases[phase] = False
        self.failures.append(f"{phase}: {why}")


def count_mismatches(block, expected) -> int:
    return int((block != expected).sum())


def reference_problem(n: int, seed: int):
    """Integer matrices small enough that float32 matmul is exact, plus the answer."""
    import torch

    gen = torch.Generator().manual_seed(seed)
    a = torch.randint(-7, 8, (n, n), generator=gen).to(torch.float32)
    b = torch.randint(-7, 8, (n, n), generator=gen).to(torch.float32)
    ref = (a.double() @ b.double()).to(torch.int64)  # exact: far below 2**53
    return a, b, ref


def _memory_test(cfg: Config, result: Result, corrupt_by) -> None:
    import torch

    words = cfg.mem_mb * 1024 * 1024 // 4
    sizes = [min(CHUNK_WORDS, words - i) for i in range(0, words, CHUNK_WORDS)]
    chunks = [torch.empty(n, dtype=torch.int32, device=cfg.device) for n in sizes]
    bad = 0
    for pattern in (*PATTERNS, "index"):
        starts = range(0, words, CHUNK_WORDS)

        def expected(start, n):
            if pattern == "index":
                return torch.arange(start, start + n, dtype=torch.int32, device=cfg.device)
            return pattern

        for chunk, start in zip(chunks, starts):
            chunk.copy_(expected(start, len(chunk))) if pattern == "index" else chunk.fill_(pattern)
        if corrupt_by and pattern == PATTERNS[0]:
            chunks[0][len(chunks[0]) // 2] ^= 1  # SIMULATED single flipped bit
        for chunk, start in zip(chunks, starts):
            bad += count_mismatches(chunk, expected(start, len(chunk)))
            result.words_checked += len(chunk)
    if bad:
        note = f" ({corrupt_by.label}: one bit flipped on purpose)" if corrupt_by else ""
        result.fail("memory", f"{bad} mismatched word(s){note}")


def run(cfg: Config, simulated: list, baseline_tflops: float | None, read_temp=None) -> Result:
    import torch

    result = Result(phases={p: True for p in ("device", "xid")})
    began = time.monotonic()
    active = {f.fault: f for f in simulated if f.simulated and f.action == rules.DRAIN
              and f.fault != "xid"}
    xids = [f for f in simulated if f.simulated and f.fault == "xid" and f.action == rules.DRAIN]

    if "gpu_missing" in active:
        result.fail("device", f"{active['gpu_missing'].label}: treating the GPU as absent")
        return result
    if cfg.device == "cuda" and not torch.cuda.is_available():
        result.fail("device", "no CUDA device")
        return result
    for f in xids:
        if f.code not in MEMORY_XIDS:
            result.fail("xid", f"{f.label} reported during burn-in")

    corrupt_by = active.get("ecc_uncorrectable") or next((f for f in xids if f.code in MEMORY_XIDS), None)
    result.phases["memory"] = True
    try:
        _memory_test(cfg, result, corrupt_by)
    except RuntimeError as exc:
        result.fail("memory", f"could not run: {exc}")

    read_temp = read_temp or gpu.read_temperature
    hot = active.get("over_temp")
    slow = active.get("slow_gpu")
    result.phases["matmul"] = True
    torch.backends.cuda.matmul.allow_tf32 = False  # exactness requires full float32
    a, b, ref = reference_problem(cfg.matrix_size, seed=0)
    a, b, ref = a.to(cfg.device), b.to(cfg.device), ref.to(cfg.device)
    sync = torch.cuda.synchronize if cfg.device == "cuda" else (lambda: None)
    (a @ b), sync()  # warm-up, not timed

    times, next_temp = [], 0.0
    start = time.monotonic()
    while time.monotonic() - start < cfg.seconds:
        if time.monotonic() >= next_temp:
            next_temp = time.monotonic() + 1.0
            temp = 95 if hot else read_temp()
            if temp is not None:
                result.phases.setdefault("temperature", True)
                result.max_temp_c = max(temp, result.max_temp_c or temp)
                if temp >= health_check.OVER_TEMP_C:
                    note = f" ({hot.label}: reading replaced)" if hot else ""
                    result.fail("temperature", f"{temp} C, aborting{note}")
                    break
        t0 = time.perf_counter()
        c = a @ b
        sync()
        if slow:
            time.sleep(3 * (time.perf_counter() - t0))  # SIMULATED slowdown
        times.append(time.perf_counter() - t0)
        wrong = count_mismatches(c.to(torch.int64), ref)
        if wrong:
            result.fail("matmul", f"{wrong} element(s) differ from the exact reference")
            break

    result.matmuls = len(times)
    result.phases["throughput"] = True
    if times:
        result.tflops = 2 * cfg.matrix_size**3 / statistics.median(times) / 1e12
    if baseline_tflops is None:
        result.fail("throughput", "no baseline; run: python -m gnl.burn_in --calibrate")
    elif result.phases.get("temperature", True) and result.tflops < THROUGHPUT_FLOOR * baseline_tflops:
        note = f" ({slow.label}: delay added)" if slow else ""
        result.fail("throughput", f"{result.tflops:.2f} TFLOP/s is below "
                    f"{THROUGHPUT_FLOOR:.0%} of baseline {baseline_tflops:.2f}{note}")
    result.seconds = time.monotonic() - began
    return result


def return_to_service(slurm, events: EventLog, run_burn_in, evaluate_health) -> tuple[bool, str]:
    """SPEC §8: every condition must hold or the node stays drained."""
    def blocked() -> str:
        state = slurm.state()
        if state != "drained":
            return f"node is {state}, not drained"
        if not slurm.reason().startswith("gnl:"):
            return f"drain was set by a human, leaving it (reason: {slurm.reason()})"
        return ""

    why = blocked()
    if why:
        return False, why
    events.record("burn_in_start", "drained")
    try:
        result = run_burn_in()
    except Exception as exc:
        events.record("burn_in_fail", slurm.state(), f"burn-in crashed: {exc}")
        return False, f"burn-in crashed: {exc}"
    if not result.passed:
        events.record("burn_in_fail", slurm.state(), "; ".join(result.failures),
                      any("SIMULATED" in f for f in result.failures))
        return False, "burn-in failed: " + "; ".join(result.failures)
    events.record("burn_in_pass", slurm.state())
    health = evaluate_health()
    if health.action == rules.DRAIN:
        return False, "health check still sees: " + "; ".join(f.label for f in health.findings)
    why = blocked()  # someone may have changed the node while we tested it
    if why:
        return False, why
    slurm.resume()
    state = slurm.state()
    if state != "in_service":
        return False, f"RESUME sent but the node is {state}"
    events.record("resume", state, action="resume")
    return True, "burn-in passed and health is clean"


def load_baseline(cfg: Config) -> float | None:
    try:
        saved = json.loads((config.state_dir() / "burn_in_baseline.json").read_text())
    except (OSError, ValueError):
        return None
    same = saved.get("matrix_size") == cfg.matrix_size and saved.get("device") == cfg.device
    return saved.get("tflops") if same else None


def describe(result: Result) -> str:
    phases = " ".join(f"{k}={'pass' if v else 'FAIL'}" for k, v in result.phases.items())
    lines = [f"burn-in {'PASSED' if result.passed else 'FAILED'} in {result.seconds:.1f}s: {phases}",
             f"  {result.matmuls} exact matmuls, {result.tflops:.2f} TFLOP/s median, "
             f"max temp {result.max_temp_c} C, {result.words_checked * 4 / 2**30:.1f} GiB verified"]
    return "\n".join(lines + [f"  FAIL {f}" for f in result.failures])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--seconds", type=float, default=Config.seconds)
    ap.add_argument("--mem-mb", type=int, default=Config.mem_mb)
    ap.add_argument("--size", type=int, default=Config.matrix_size)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--calibrate", action="store_true", help="record the throughput baseline")
    mode.add_argument("--resume", action="store_true", help="return the node to service if it passes")
    mode.add_argument("--json", action="store_true", help="print the result as JSON")
    args = ap.parse_args(argv)
    cfg = Config(seconds=args.seconds, mem_mb=args.mem_mb, matrix_size=args.size)
    state = config.state_dir()
    state.mkdir(parents=True, exist_ok=True)
    active = lambda: faults.load(state / "faults.json")

    if args.calibrate:
        if active():
            print("refusing to calibrate while a fault is injected")
            return 1
        result = run(cfg, [], baseline_tflops=0.0)
        print(describe(result))
        if result.passed:
            (state / "burn_in_baseline.json").write_text(json.dumps(
                {"tflops": result.tflops, "matrix_size": cfg.matrix_size, "device": cfg.device}))
            print(f"baseline recorded: {result.tflops:.2f} TFLOP/s")
        return 0 if result.passed else 1

    def burn():
        result = run(cfg, active(), load_baseline(cfg))
        if not args.json:
            print(describe(result))
        return result

    if args.resume:
        started = xid.kernel_now()
        ok, why = return_to_service(
            Slurm(config.node_name()), EventLog(state / "events.csv", config.node_name()), burn,
            lambda: health_check.evaluate(gpu.read_snapshot(), xid.read_kernel_log(), active(), started))
        if ok:
            health_check.set_watermark(state, started)
        print(f"{'RESUMED' if ok else 'NOT RESUMED'}: {why}")
        return 0 if ok else 1

    result = burn()
    if args.json:
        print(json.dumps(asdict(result)))
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
