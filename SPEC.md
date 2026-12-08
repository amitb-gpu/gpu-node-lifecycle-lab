# GPU Node Lifecycle Lab: specification

Written before the tests and the implementation. Tests are derived from this
file; if behaviour and spec disagree, one of them is a bug.

## 1. Goal and scope

Show the control loop a GPU cloud runs on every server, on one machine with one
GPU: **detect → drain → diagnose → repair → burn in → return to service**.

One node. The point is the loop, not scale.

Two honesty rules apply everywhere:

1. A fault that was injected is labelled `SIMULATED` in every log line, event
   row, Slurm drain reason, API record and report that mentions it.
2. A health signal that cannot be read is reported as `unsupported`,
   `unreadable` or `blind`. It is never reported as `ok`.

## 2. Platform facts this design depends on

Observed on the target machine (Windows 11, WSL2 Ubuntu 26.04, RTX 5090):

- The GPU is `/dev/dxg`; there is no `/dev/nvidia0`. Slurm 25.11 discards a GPU
  GRES with no `File=`, so the GRES uses `File=/dev/dxg`
  (`results/gres_probe.txt`).
- No passwordless root and no Docker integration. Slurm and MUNGE are the
  distribution's own packages unpacked into a private prefix and run as the
  ordinary user. Consequence: no cgroups, so no resource or device isolation.
- NVML supports temperature on this card. ECC counters, retired pages and row
  remapping return `Not Supported`.
- The NVIDIA kernel driver runs on the Windows side, so NVIDIA XID messages do
  not reach the WSL kernel log.

## 3. Health signals

Each source yields a status and zero or more findings.

| Source | Real reading | Status values |
|---|---|---|
| GPU visible | NVML device count ≥ expected (1) | `ok`, `fault` |
| Temperature | NVML GPU temperature | `ok`, `fault`, `unsupported` |
| ECC | NVML volatile uncorrectable count | `ok`, `fault`, `unsupported` |
| Retired pages | NVML pending retirement | `ok`, `fault`, `unsupported` |
| Row remap | NVML pending / failed remap | `ok`, `fault`, `unsupported` |
| Kernel log XIDs | `dmesg` lines `NVRM: Xid (...): <code>` | `ok`, `fault`, `unreadable`, `blind` |

`blind` means the log can be read but cannot contain XIDs on this platform
(WSL2). XID lines are still parsed if present. Only lines newer than the
acknowledgement watermark (§8) count.

A **finding** is `(fault, code, simulated, detail, since)`. `since` identifies
the occurrence (injection time, kernel timestamp, or first time seen).

## 4. Rules table

One table (`src/gnl/rules.py`) maps a finding to `drain`, `warn` or `ignore`.
No other module decides this. It is a lab policy for review, not NVIDIA's
official guidance.

| Fault | Meaning | Action |
|---|---|---|
| `gpu_missing` | fewer GPUs than expected, or NVML cannot start | drain |
| `over_temp` | temperature ≥ 90 °C | drain |
| `high_temp` | 85 ≤ temperature < 90 °C | warn |
| `ecc_uncorrectable` | uncorrectable ECC count > 0 | drain |
| `retired_pages_pending` | page retirement waiting for reset | drain |
| `row_remap_failed` | row remap failed | drain |
| `row_remap_pending` | row remap waiting for reset | drain |
| `slow_gpu` | throughput below the burn-in floor | drain |
| `check_error` | a source could not be evaluated | warn |
| `xid` 48 | double-bit ECC error | drain |
| `xid` 74 | NVLink error | drain |
| `xid` 79 | GPU has fallen off the bus | drain |
| `xid` 95 | uncontained ECC error | drain |
| `xid` 119 | GSP RPC timeout | drain |
| `xid` 63 | row remap / page retirement recorded | warn |
| `xid` 94 | contained ECC error | warn |
| `xid` 13 | graphics engine exception (usually the application) | ignore |
| `xid` 31 | GPU memory page fault (usually the application) | ignore |
| `xid` 43 | GPU stopped processing a channel (application) | ignore |
| `xid` 45 | preemptive channel cleanup | ignore |
| `xid` other | not in this table | warn |

An unknown non-XID fault name is a programming error and raises.

The overall action for several findings is the most severe: drain > warn >
ignore. No findings means no action.

## 5. Fault injection

`faults.json` lives in the state directory:

```json
{"faults": [{"type": "xid", "code": 79, "injected_at": "2026-12-08T18:00:00Z"}]}
```

Types: `xid` (requires `code`), `ecc_uncorrectable`, `gpu_missing`, `over_temp`,
`slow_gpu`. Every finding built from this file has `simulated=true`.

CLI: `python -m gnl.inject inject <type> [--code N]`,
`clear <type> [--code N]`, `clear --all`, `list`.

- Injecting a fault that is already active changes nothing.
- Clearing a fault that is not active succeeds and changes nothing.
- `xid` without `--code`, or `--code` on another type, is an error.
- A missing file means no faults. A malformed file produces a `check_error`
  finding (warn); it neither invents nor hides hardware faults.

## 6. Health check (`gnl.health_check`)

Runs as Slurm's `HealthCheckProgram`, every 30 s, in any node state.

1. Collect real findings (§3) and simulated findings (§5).
2. Decide the action with the rules table.
3. Apply it:
   - **drain**: if the node is not already draining/drained, run
     `scontrol update NodeName=<node> State=DRAIN Reason="gnl: <labels>"`.
     If it already is, issue nothing and keep the original reason (including a
     reason set by a human).
   - **warn**: log it. One event per new occurrence, not one per run.
   - **ignore**: print it, nothing else.
4. Record an event when the observed node state differs from the last one
   recorded (§9).

The health check **never resumes** a node. Clearing a fault is not enough;
return to service goes through burn-in.

Exit code: 0 if the decided action was applied (or none was needed); 1 if a
drain was needed and could not be applied.

**Running jobs.** `State=DRAIN` does not kill jobs. A running job continues, the
node shows `draining`, no new job starts, and the node shows `drained` when the
last job ends. Queued jobs wait. (A real GPU that fell off the bus would crash
its job; a simulated one cannot.)

## 7. Burn-in (`gnl.burn_in`)

A bounded stress and correctness check. Default 60 s of compute, hard cap 300 s,
default 2048 MiB for the memory test. Phases:

1. **device**: the GPU opens.
2. **memory**: write patterns (`0x00000000`, `0xFFFFFFFF`, `0xAAAAAAAA`,
   `0x55555555`, index-as-value), read back, compare. Covers only the allocated
   block, not all of VRAM.
3. **matmul**: multiply small-integer matrices on the GPU and compare **bit for
   bit** with an exact integer reference computed on the CPU. Values are chosen
   so float32 is exact, so there is no tolerance.
4. **temperature**: sampled during the run; ≥ 90 °C aborts.
5. **throughput**: measured TFLOP/s must be ≥ 60 % of the calibrated baseline.
   `--calibrate` records the baseline (refused while any fault is injected, or
   if the run itself fails). With no baseline, burn-in **fails**.

Every phase that fails is named in the result.

Simulated faults act on the phase that would catch the real thing, so the real
detector code is what fails:

| Injected | Effect in burn-in |
|---|---|
| `gpu_missing` | device phase fails |
| `ecc_uncorrectable`, `xid` 48 / 95 | one bit is flipped before the memory read-back compare |
| `slow_gpu` | padding delay lowers measured throughput |
| `over_temp` | temperature reading replaced with 95 °C |
| other drain-level `xid` | "XID during burn-in" failure |

Warn- and ignore-level XIDs do not fail burn-in.

## 8. Return to service

`python -m gnl.burn_in --resume` resumes the node only if **all** hold:

1. The node is `drained` (not `draining`: burn-in must not share the GPU with a
   job).
2. Its reason starts with `gnl:`. A drain set by a human is left alone.
3. Burn-in passes.
4. A fresh health evaluation, run after burn-in, has no drain-level finding.

Conditions 1 and 2 are checked before burn-in starts. If all hold:
`scontrol update NodeName=<node> State=RESUME`, and XIDs older than the burn-in
start are acknowledged so a repaired fault is not re-detected.

Sending the command is not success. Slurm briefly reports
`IDLE+NOT_RESPONDING` after `RESUME`, so wait until the node is seen
`in_service`; if it is not within 30 s, report failure.

## 9. Events and report

`events.csv` columns:

`timestamp_utc, node, event, fault, simulated, action, node_state, time_in_prev_state_s`

- `event`: `inject`, `clear`, `warn`, `drain`, `state_change`, `burn_in_start`,
  `burn_in_pass`, `burn_in_fail`, `resume`.
- `node_state` is the lifecycle view of Slurm's state: `in_service` (idle,
  allocated, mixed, completing), `draining`, `drained`, `down`, `unknown`.
- `time_in_prev_state_s` is filled on the row where `node_state` changes.
- State changes made by Slurm itself (for example draining → drained) are seen
  at the next health check or burn-in, so they have up to 30 s of lag.
- Concurrent writers must not corrupt the file.

`python -m gnl.report` prints the timeline, and per incident (a `drain` followed
by a `resume`): detection latency (inject → drain, when an injection preceded
it) and time from detection to back in service. It prints means over closed
incidents and lists open ones separately.

## 10. Demo (`scripts/demo.sh`)

One command, real Slurm, real GPU: healthy → job runs → long job running →
inject XID 79 → health check (run by Slurm, not by the script) drains → running
job finishes → a new job stays pending → "repair" (clear the fault) → burn-in →
resume → the pending job runs. Output goes to `results/`. Paths under the home
directory and the host name are scrubbed.

## 11. Phase 2

### 11.1 Redfish BMC stand-in

`sushy-tools` emulator with its fake driver, bound to 127.0.0.1. It stands in
for a server's BMC. The repair step reads system info, sends `ForceOff`, waits
until `PowerState` is `Off`, sends `On`, waits until `On`. Failure to reach
either state within a timeout fails the repair. Nothing is really power-cycled.

### 11.2 Lifecycle state machine

States: `NEW, BURN_IN, HEALTHY, IN_SERVICE, DRAINING, REPAIR, RETIRED`.

Valid transitions (everything else is rejected):

| From | To | Meaning |
|---|---|---|
| NEW | BURN_IN | acceptance test |
| BURN_IN | HEALTHY | passed |
| BURN_IN | REPAIR | failed |
| HEALTHY | IN_SERVICE | scheduler may use it |
| HEALTHY | DRAINING | fault before it took work |
| IN_SERVICE | DRAINING | fault |
| DRAINING | REPAIR | no jobs left |
| REPAIR | BURN_IN | repaired, prove it |
| REPAIR | RETIRED | repeat offender |

Rules:

- Asking for the state a node is already in succeeds, changes nothing and adds
  no history (safe to retry).
- An invalid transition raises, and changes nothing.
- Every transition is kept in the node's history with a time and a reason.
- Fault reports carry a `fault_id`. The same id counts once, however often sent,
  so a late retry cannot drain a repaired node again.
- An **incident** is one entry into DRAINING. Further faults reported while the
  node is already out of service belong to the same incident (two symptoms of
  one failure do not count twice).
- A node with **3 or more incidents within 30 days** is a repeat offender: on
  entering REPAIR it goes to RETIRED, and it cannot go from REPAIR to BURN_IN.
  RETIRED is final.
- Before **any** burn-in, including acceptance of a NEW node, the node is
  fenced: the scheduler cannot place work on it. If it cannot be fenced, or a job
  is still running on it, burn-in does not start. Only `activate` lifts the fence.
- A side effect (drain, resume, power cycle, burn-in) that fails leaves the node
  in a state from which retrying works. The state never claims something
  happened that did not.

### 11.3 Service (FastAPI)

Only gated operations are exposed; there is no "set any state" endpoint.

| Endpoint | Effect |
|---|---|
| `POST /nodes` | register (idempotent; a different `simulated` flag is a conflict) |
| `GET /nodes`, `GET /nodes/{id}` | state, history, faults |
| `POST /nodes/{id}/faults` | record a fault; apply the rules table; maybe drain |
| `POST /nodes/{id}/repair` | require no running jobs; DRAINING → REPAIR; power-cycle |
| `POST /nodes/{id}/burn-in` | → BURN_IN, run it, → HEALTHY or REPAIR |
| `POST /nodes/{id}/activate` | HEALTHY → IN_SERVICE; resume in Slurm |
| `GET /guardrail` | limit, tripped, held nodes |
| `POST /guardrail/approve/{id}` | a named human drains one held node |
| `POST /guardrail/reset` | a named human re-arms auto-drain; refused while nodes are held |

Invalid transitions return 409. A failed side effect returns 502. State and
history persist across restarts. The service listens on 127.0.0.1 only and has
no authentication; it is a lab.

When the health check is configured with the service URL it reports drain-level
faults to the service instead of draining itself. If the service cannot be
reached it drains directly (fail safe). If the service answers `held`, it does
not drain. If the service answers anything else but Slurm still shows the node
in service, it drains directly: the fault is being observed right now, so a
service that has lost track of the node (for example after a manual
`scontrol ... State=RESUME`) must not leave it taking work.

### 11.4 Mass-event guardrail

If auto-draining one more node would put **more than N** nodes out of service
for faults at once (default N = 2), do not drain it: mark it held, trip the
guardrail, and hold every later auto-drain until a human re-arms it. With one
real node, this is demonstrated on a **simulated inventory inside the state
machine only**; simulated nodes have no Slurm or Redfish calls and are labelled.

## 12. Tests

Written from this file before the implementation.

- Rules table: every row of §4 maps to its action; severity combination.
- Health check: healthy snapshot → no action; each simulated fault → correct
  action and `SIMULATED` label; real over-temp / missing GPU are not labelled;
  idempotent drain; human drain left alone; never resumes.
- XID parser on sample kernel-log lines and the watermark.
- Fault file / inject CLI behaviour in §5.
- Events and report arithmetic.
- Burn-in: passes on a healthy GPU; fails under each simulated fault, in the
  phase named in §7; fails with no baseline.
- Resume gate: every condition in §8.
- State machine: every valid transition, every invalid pair, idempotency,
  retirement, guardrail, failed side effects.
- Redfish power cycle against the emulator.
- Integration (marker `slurm`): inject → DRAIN seen in `sinfo` → clear →
  burn-in → RESUME seen.
- **Test the tests**: break rules on purpose and confirm tests fail
  (`scripts/test_the_tests.py`).

## 13. Not in scope

Multiple real nodes, InfiniBand, DCGM, real BMC, firmware updates,
authentication, killing or requeueing running jobs, reading Windows event logs.
