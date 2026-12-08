"""A short, bounded PyTorch CUDA workload for the lab's test job."""
import argparse
import os
import time

import torch


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=5.0)
    ap.add_argument("--size", type=int, default=2048)
    args = ap.parse_args()
    if not torch.cuda.is_available():
        raise SystemExit("no CUDA device visible to this job")
    print(f"device={torch.cuda.get_device_name(0)} "
          f"CUDA_VISIBLE_DEVICES={os.environ.get('CUDA_VISIBLE_DEVICES')}", flush=True)
    a = torch.randn(args.size, args.size, device="cuda")
    n, start = 0, time.monotonic()
    while time.monotonic() - start < args.seconds:
        b = a @ a
        torch.cuda.synchronize()
        n += 1
        time.sleep(0.02)  # leave headroom; this is a smoke test, not a benchmark
    print(f"ok: {n} matmuls in {time.monotonic() - start:.1f}s, finite={bool(torch.isfinite(b).all())}")


if __name__ == "__main__":
    main()
