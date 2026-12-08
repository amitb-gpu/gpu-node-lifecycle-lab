# GPU Node Lifecycle Lab

## In plain words

**The problem.** GPU clouds run thousands of servers, and hardware breaks every
day. Meta reported 466 job interruptions in 54 days while training Llama 3 on
16,000 GPUs; 47 were planned, and 78% of the other 419 were traced to confirmed
or suspected hardware problems
([Llama 3 paper, §3.3.4](https://arxiv.org/abs/2407.21783)). Scaled in a straight
line to 24,000 GPUs, that is about nine a day (my arithmetic, not Meta's). Nobody can handle that by hand,
so the care of each server has to be software.

**What this is.** That software loop, in miniature, on one PC with one RTX 5090:

1. **Notice** that a GPU has a problem.
2. **Stop giving it new work** (without killing the work already running).
3. **Repair** it.
4. **Prove** it is healthy again with a stress test.
5. **Put it back** to work.

**How.** It uses Slurm, the job scheduler found on many GPU clusters, with a
health check that Slurm runs every 30 seconds. Faults are **simulated** on
request (the GPU is fine) and labelled `SIMULATED` everywhere they appear. The
scheduler, the GPU jobs, the stress test and the health readings are real.

**What happened.** The whole loop runs from one command. In the recorded run the
server stopped taking new work 21 seconds after the fault appeared, the job
already running finished normally, an attempt to return it before the repair was
refused, and it went back to work only after passing a one-minute stress test.

**Why it matters.** The interesting part is not detecting a fault. It is the
rules around it: running jobs finish, a repaired server is not trusted until it
passes a test, a drain that a person set is never undone by software, and if many
servers appear to fail at once the automation stops and asks a human.

> One node. This shows the control loop, not scale. The failure figures above are
> Meta's; every measurement of this lab comes from a real run saved in
> [`results/`](results/).

## The demo

```bash
scripts/demo.sh
```

One recorded run, started from an empty install
([full output](results/demo_output.txt), [events](results/events.csv)):

| Time (UTC) | What happened | Node |
|---|---|---|
| 19:01:58 | Slurm's health check: healthy | in service |
| 19:02:06 | `SIMULATED` XID 79 injected while a job is running | in service |
| 19:02:28 | Health check drains the node. The running job continues; a new job waits | draining |
| 19:03:28 | The running job finishes normally | drained |
| 19:03:39 | Return attempted before repair: burn-in fails, **refused** | drained |
| 19:03:40 | "Repair": the simulated fault is cleared. The node stays drained | drained |
| 19:05:13 | Burn-in passes | drained |
| 19:05:14 | Node resumed; the waiting job runs | in service |

- **Detection:** 21.2 s from injection to drain (Slurm runs the check every 30 s).
- **Detection to back in service:** 166.0 s. Most of that is deliberate: 60 s
  letting the running job finish, about 32 s showing that clearing the fault does
  not resume the node, and two burn-ins. It is not a measure of repair time.
- **Burn-in that let it back:** 156,170 matrix multiplications matching the exact
  answer bit for bit, 10.0 GiB of memory pattern checks, 63.44 TFLOP/s, peak 72 °C.

The moment of the drain, as Slurm reports it:

```
gpunode01 draining gnl: SIMULATED xid=79 (GPU has fallen off the bus)

JOBID NAME     STATE   REASON
3     gpu-test PENDING Nodes required for job are DOWN, DRAINED or reserved for jobs in higher priority partitions
2     gpu-test RUNNING None
```

**Running jobs are not killed.** `DRAIN` stops new work and lets current work
finish. A GPU that had really fallen off the bus would crash its job; a simulated
one cannot.

### Every fault against the real GPU

From [`results/fault_matrix.txt`](results/fault_matrix.txt) (baseline 63.41 TFLOP/s):

| Injected (`SIMULATED`) | Health check says | Burn-in | Caught by |
|---|---|---|---|
| nothing | no action | pass | |
| XID 79 | drain | fail | XID during test |
| XID 48 | drain | fail | memory compare |
| XID 63 | warn | pass | |
| XID 13 | ignore | pass | |
| uncorrectable memory errors | drain | fail | memory compare |
| GPU missing | drain | fail | device open |
| over temperature | drain | fail | temperature limit |
| slow GPU | drain | fail | speed floor (14.51 TFLOP/s) |

### Phase 2: the same loop behind a service

`scripts/demo_phase2.sh` ([output](results/demo_phase2_output.txt)) adds an HTTP
lifecycle service and an emulated server management chip:

- Slurm's health check reports the fault to the service, which drains the node.
- Repair power-cycles the emulated server over the Redfish API (observed `Off`,
  then `On`), then burn-in and return to service.
- Retrying a step is harmless; repairing a healthy node is rejected (HTTP 409).
- **Guardrail** (`SIMULATED` inventory, limit 2): four nodes fail together, two
  are drained, two are **held** until a named human approves them.
- A `SIMULATED` node with a third incident is retired.

### Tests

194 tests pass, plus the Slurm integration test
([`results/pytest.txt`](results/pytest.txt)). To check the tests can fail, 13
deliberate bugs were planted one at a time and
[all 13 were caught](results/test_the_tests.txt).

## Run it

Needs WSL2 with Ubuntu 26.04, an NVIDIA GPU and conda. No root. That is the only
setup tested: the install script fetches that release's package names, and on
native Linux `slurm/gres.conf` would need `/dev/nvidia0` instead of `/dev/dxg`.

```bash
conda env create -f environment.yml
```

```bash
conda activate gpu-node-lab
```

```bash
scripts/demo.sh
```

The first run installs Slurm into `~/.local/share/gpu-node-lab` (Ubuntu's own
packages, unpacked without `sudo`) and records a speed baseline for your GPU.

| Command | What it does |
|---|---|
| `scripts/demo.sh` | Phase 1: fault, drain, repair, burn-in, resume |
| `scripts/demo_phase2.sh` | Adds the lifecycle service, emulated BMC and guardrail |
| `pytest` | Unit, GPU and Redfish tests |
| `pytest -m slurm` | Integration test against the running Slurm |
| `python scripts/test_the_tests.py` | Breaks the code on purpose; the tests must notice |
| `scripts/slurm.sh stop` | Stop the lab's Slurm |

## What is in it

| Piece | Role |
|---|---|
| [`health_check.py`](src/gnl/health_check.py) | Slurm's `HealthCheckProgram`. Reads the GPU, drains the node. Never resumes it |
| [`rules.py`](src/gnl/rules.py) | One table: fault → drain, warn or ignore |
| [`burn_in.py`](src/gnl/burn_in.py) | Memory patterns, bit-exact matrix maths, temperature, speed floor; the only way back |
| [`inject.py`](src/gnl/inject.py) | Turn simulated faults on and off |
| [`report.py`](src/gnl/report.py) | Timeline and recovery times from `events.csv` |
| [`lifecycle.py`](src/gnl/lifecycle.py), [`service.py`](src/gnl/service.py) | State machine, guardrail, HTTP API |
| [`redfish.py`](src/gnl/redfish.py) | Power-cycles an emulated server management chip (BMC) |
| [`SPEC.md`](SPEC.md) | Written first; the tests come from it |

The decision rules, in short (full table in [SPEC.md §4](SPEC.md)):

- **Drain:** GPU missing, XID 48 / 74 / 79 / 95 / 119, uncorrectable memory
  errors, pending page retirement or row remap, 90 °C or hotter, too slow.
- **Warn:** XID 63 / 94 and unlisted XIDs, 85–89 °C, a reading that failed.
- **Ignore:** XID 13 / 31 / 43 / 45, which usually mean the program, not the GPU.

(An XID is NVIDIA's numbered error report.)

Phase 2 states:

```mermaid
stateDiagram-v2
    [*] --> NEW
    NEW --> BURN_IN
    BURN_IN --> HEALTHY: passed
    BURN_IN --> REPAIR: failed
    HEALTHY --> IN_SERVICE
    HEALTHY --> DRAINING: fault
    IN_SERVICE --> DRAINING: fault
    DRAINING --> REPAIR: jobs finished
    REPAIR --> BURN_IN
    REPAIR --> RETIRED: 3 incidents in 30 days
```

## What WSL2 made difficult

| Problem | What was done |
|---|---|
| The GPU is `/dev/dxg`; there is no `/dev/nvidia0` | GPU resource points at `/dev/dxg` |
| A count-only GPU resource (no `File=`) is silently dropped by Slurm 25.11 | Same fix; every variant tried is in [`results/gres_probe.txt`](results/gres_probe.txt) |
| No passwordless root | Slurm and MUNGE run as the ordinary user from a private folder |
| Slurm starts the health check with a clean environment, losing the library path | Library path written into the private binaries with `patchelf` |
| Slurm shows `IDLE+NOT_RESPONDING` just after `RESUME` | Wait until the node is really back before recording success |
| PyTorch 2.15.0 crashed on the first GPU call on this machine | Pinned to 2.14.1 |

## Honest limits

- **One node.** The multi-node guardrail runs on invented entries inside the
  state machine, labelled `SIMULATED`.
- **Faults are simulated.** No real hardware failure was observed or caused. In
  burn-in, a simulated fault is applied where the real one would be caught (for
  example one bit is flipped on purpose before the memory comparison).
- **A consumer GPU reports little.** On this RTX 5090, NVML gives temperature and
  presence; error counters, page retirement and row remapping return "not
  supported", and the health check says `unsupported`, not `ok`. NVIDIA's
  data-center tool DCGM is limited on GeForce, so the lab reads NVML directly.
- **Real XIDs are invisible here.** Under WSL2 the NVIDIA driver runs in Windows,
  so XID messages never reach the Linux kernel log. The health check reports that
  source as `blind`. The XID parser is tested on sample lines only.
- **No isolation.** Without root there are no cgroups: Slurm counts the GPU but
  cannot stop another process from using it.
- **Redfish is an emulator** (OpenStack `sushy-tools`). Nothing is power-cycled,
  and it cannot fix anything; the demo script clears the simulated fault.
- **Burn-in is short** and tests a 2 GiB block, not all of the GPU's memory.
- **No InfiniBand**, no authentication on the API, no job requeueing.

## Taking it to a fleet

- **One source of truth for inventory** (serial numbers, rack position, firmware
  versions, history) in a database, replacing the JSON file.
- **Many workers** pulling repair and burn-in tasks from a queue, with per-node
  locks so retries stay safe.
- **Canary firmware and driver rollouts:** a few nodes first, widen only if their
  fault rate stays flat, roll back automatically otherwise.
- **Guardrails per failure domain** (rack, power feed, switch), not one global
  number, so a bad rack does not freeze repairs everywhere.
- **Kubernetes alongside Slurm:** the same decision should `cordon` and `drain`
  the node there, and a node returns only when both agree.
- **Multi-node burn-in** over the real network fabric, because many faults only
  show up when GPUs talk to each other.

## License

MIT
