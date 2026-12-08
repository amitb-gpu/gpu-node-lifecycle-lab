"""Break the code on purpose and require the tests to notice.

Each mutation is applied to a throwaway copy of src/. A mutation whose target
text is missing is an error, so none can silently do nothing.
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

# (what we break, file, original text, broken text, test file that must fail)
MUTATIONS = [
    ("XID 79 only warns", "rules.py",
     '("xid", 79): (DRAIN,', '("xid", 79): (WARN,', "test_rules.py"),
    ("application XID 13 drains the node", "rules.py",
     '("xid", 13): (IGNORE,', '("xid", 13): (DRAIN,', "test_rules.py"),
    ("simulated faults lose their label", "findings.py",
     '"SIMULATED " if self.simulated else ""', '""', "test_health_check.py"),
    ("over-temperature threshold raised to 100 C", "health_check.py",
     "OVER_TEMP_C, HIGH_TEMP_C = 90, 85", "OVER_TEMP_C, HIGH_TEMP_C = 100, 85", "test_health_check.py"),
    ("unsupported counters reported as ok", "health_check.py",
     '"unsupported" if value is None', '"ok" if value is None', "test_health_check.py"),
    ("human drains get resumed", "burn_in.py",
     'if not slurm.reason().startswith("gnl:"):', "if False:", "test_resume_gate.py"),
    ("resume ignores the post burn-in health check", "burn_in.py",
     "if health.action == rules.DRAIN:", "if False:", "test_resume_gate.py"),
    ("memory compare always passes", "burn_in.py",
     "return int((block != expected).sum())", "return 0", "test_burn_in.py"),
    ("no baseline is treated as a pass", "burn_in.py",
     'result.fail("throughput", "no baseline; run: python -m gnl.burn_in --calibrate")', "pass",
     "test_burn_in.py"),
    ("state machine lets a node skip burn-in", "lifecycle.py",
     "(S.DRAINING, S.REPAIR), (S.REPAIR, S.BURN_IN),",
     "(S.DRAINING, S.REPAIR), (S.REPAIR, S.IN_SERVICE), (S.REPAIR, S.BURN_IN),", "test_lifecycle.py"),
    ("guardrail lets one extra node through", "lifecycle.py",
     "out + 1 > self.max_out", "out > self.max_out", "test_lifecycle.py"),
    ("a retried fault report counts again", "lifecycle.py",
     'if any(f["fault_id"] == fault_id for f in node.faults):', "if False:", "test_lifecycle.py"),
    ("repeat offenders are never retired", "lifecycle.py",
     "return len(incidents) >= RETIRE_AFTER", "return False", "test_lifecycle.py"),
]


def run_tests(src: Path, test_file: str) -> int:
    env = dict(os.environ, PYTHONPATH=str(src), PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider",
         "-m", "not slurm and not gpu", str(REPO / "tests" / test_file)],
        cwd=REPO, env=env, capture_output=True, text=True).returncode


def main() -> int:
    survivors = 0
    with tempfile.TemporaryDirectory() as tmp:
        for name, filename, original, broken, test_file in MUTATIONS:
            src = Path(tmp) / "src"
            shutil.rmtree(src, ignore_errors=True)
            shutil.copytree(REPO / "src", src, ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"))
            if run_tests(src, test_file) != 0:
                raise SystemExit(f"control failed: {test_file} does not pass unmodified")
            target = src / "gnl" / filename
            text = target.read_text()
            if text.count(original) != 1:
                raise SystemExit(f"mutation '{name}': target text found {text.count(original)} times")
            target.write_text(text.replace(original, broken))
            caught = run_tests(src, test_file) == 1  # 1 = tests ran and failed
            survivors += not caught
            print(f"{'CAUGHT  ' if caught else 'SURVIVED'} {name}  ({test_file})")
    print(f"{len(MUTATIONS) - survivors}/{len(MUTATIONS)} deliberate breakages caught")
    return 1 if survivors else 0


if __name__ == "__main__":
    raise SystemExit(main())
