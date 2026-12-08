"""SPEC §7. CPU runs exercise the same detector code; gpu-marked runs use CUDA."""
import pytest

from gnl import burn_in
from gnl.findings import Finding

CPU = burn_in.Config(seconds=0.5, mem_mb=8, matrix_size=256, device="cpu")
TINY_BASELINE = 1e-9


def sim(fault, code=None):
    return [Finding(fault, code, simulated=True, since="t")]


def run(findings=(), baseline=TINY_BASELINE, cfg=CPU, temp=lambda: 40):
    return burn_in.run(cfg, list(findings), baseline_tflops=baseline, read_temp=temp)


def test_healthy_passes():
    r = run()
    assert r.passed, r.failures
    assert set(r.phases) >= {"device", "memory", "matmul", "temperature", "throughput"}
    assert all(r.phases.values())
    assert r.tflops > 0


def test_no_baseline_fails():
    r = run(baseline=None)
    assert not r.passed and r.phases["throughput"] is False


@pytest.mark.parametrize("fault,code,phase", [
    ("gpu_missing", None, "device"),
    ("ecc_uncorrectable", None, "memory"),
    ("xid", 48, "memory"),
    ("xid", 95, "memory"),
    ("over_temp", None, "temperature"),
    ("xid", 79, "xid"),
])
def test_simulated_fault_fails_in_the_right_phase(fault, code, phase):
    r = run(sim(fault, code))
    assert not r.passed and r.phases[phase] is False
    assert any("SIMULATED" in f for f in r.failures)


def test_slow_gpu_is_caught_by_the_throughput_floor():
    baseline = run().tflops
    r = run(sim("slow_gpu"), baseline=baseline)
    assert not r.passed and r.phases["throughput"] is False
    assert r.tflops < 0.6 * baseline
    assert any("SIMULATED" in f for f in r.failures)


@pytest.mark.parametrize("code", [13, 63])
def test_non_drain_xid_does_not_fail(code):
    assert run(sim("xid", code)).passed


def test_real_over_temperature_fails_without_label():
    r = run(temp=lambda: 93)
    assert not r.passed and r.phases["temperature"] is False
    assert not any("SIMULATED" in f for f in r.failures)


def test_memory_compare_catches_one_flipped_bit():
    import torch

    block = torch.zeros(1024, dtype=torch.int32)
    assert burn_in.count_mismatches(block, 0) == 0
    block[517] = 1
    assert burn_in.count_mismatches(block, 0) == 1


def test_matmul_reference_is_exact():
    import torch

    a, b, ref = burn_in.reference_problem(128, seed=0)
    assert ref.dtype == torch.int64
    assert torch.equal((a @ b).to(torch.int64), ref)
    assert a.abs().max() ** 2 * 128 < 2**24  # every partial sum is exact in float32


def test_duration_is_capped():
    with pytest.raises(ValueError):
        burn_in.Config(seconds=301)


@pytest.mark.gpu
def test_healthy_real_gpu_passes():
    cfg = burn_in.Config(seconds=3, mem_mb=256, matrix_size=2048)
    r = burn_in.run(cfg, [], baseline_tflops=TINY_BASELINE)
    assert r.passed, r.failures


@pytest.mark.gpu
def test_simulated_fault_fails_on_real_gpu():
    cfg = burn_in.Config(seconds=2, mem_mb=64, matrix_size=1024)
    r = burn_in.run(cfg, sim("ecc_uncorrectable"), baseline_tflops=TINY_BASELINE)
    assert not r.passed and r.phases["memory"] is False


def test_one_wrong_matmul_element_fails_the_run(monkeypatch):
    good = burn_in.reference_problem

    def off_by_one(n, seed):
        a, b, ref = good(n, seed)
        ref[3, 5] += 1
        return a, b, ref

    monkeypatch.setattr(burn_in, "reference_problem", off_by_one)
    r = run()
    assert not r.passed and r.phases["matmul"] is False
