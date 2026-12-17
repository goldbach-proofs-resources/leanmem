"""Tests for isolated per-run artifacts, schema v2, timeout cleanup, and failure classification (#3, #4)."""

from __future__ import annotations

import json
import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import time
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from leanmem_pkg import runner, schema  # noqa: E402


def _make_mock_lean(directory: pathlib.Path, mode: str) -> pathlib.Path:
    """Create a cross-platform mock executable mimicking `lean`."""
    script = directory / f"mock_lean_{mode}.py"
    script.write_text(
        f"""
import pathlib, sys, time
args = sys.argv[1:]
if "--version" in args:
    print("Lean (version 4.36.0, mock-target, Release)")
    sys.exit(0)
src = pathlib.Path(args[-1])
out_idx = args.index("-o") if "-o" in args else -1
olean = pathlib.Path(args[out_idx + 1]) if out_idx >= 0 else None
is_split = "part_" in src.read_text(encoding="utf-8")
mode = {mode!r}
if mode == "ok":
    if olean is not None:
        olean.write_bytes(b"mock-olean")
    if is_split:
        print("'LeanMem.result' depends on axioms: [propext]")
    else:
        print("'LeanMem.result' does not depend on any axioms")
    sys.exit(0)
if mode == "fail_whole":
    if not is_split:
        print("Whole.lean:10:2: error: synthetic compile failure")
        sys.exit(1)
    if olean is not None:
        olean.write_bytes(b"mock-olean")
    print("'LeanMem.result' depends on axioms: [propext]")
    sys.exit(0)
if mode == "timeout_whole":
    if not is_split:
        time.sleep(10)
    if olean is not None:
        olean.write_bytes(b"mock-olean")
    print("'LeanMem.result' depends on axioms: [propext]")
    sys.exit(0)
sys.exit(2)
""".lstrip(),
        encoding="utf-8",
    )
    if os.name == "nt":
        wrapper = directory / f"mock_lean_{mode}.cmd"
        wrapper.write_text(f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
        return wrapper
    wrapper = directory / f"mock_lean_{mode}.sh"
    wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)
    return wrapper


class TestFailureClassification(unittest.TestCase):
    def test_all_required_reasons(self) -> None:
        self.assertEqual(runner.classify_outcome(returncode=0)["reason"], "ok")
        self.assertEqual(
            runner.classify_outcome(returncode=137, cgroup_events={"oom": 1, "oom_kill": 1})["reason"],
            "cgroup_oom",
        )
        self.assertEqual(
            runner.classify_outcome(returncode=137, thrash_abort=True, thrash_evidence={"reason": "psi"})["reason"],
            "thrash_abort",
        )
        self.assertEqual(
            runner.classify_outcome(returncode=1, log_text="excessive memory consumption detected")["reason"],
            "lean_mem_limit",
        )
        self.assertEqual(
            runner.classify_outcome(returncode=1, log_text="(deterministic) timeout at whnf; maximum number of heartbeats reached")["reason"],
            "heartbeat_exhausted",
        )
        self.assertEqual(
            runner.classify_outcome(returncode=-9, timed_out=True)["reason"],
            "wall_timeout",
        )
        self.assertEqual(
            runner.classify_outcome(returncode=None, cancelled=True)["reason"],
            "cancelled",
        )
        self.assertEqual(
            runner.classify_outcome(returncode=1, log_text="foo.lean:1:0: error: type mismatch")["reason"],
            "compile_error",
        )
        self.assertEqual(
            runner.classify_outcome(returncode=1, phase="replay", log_text="replay failed: hash mismatch")["reason"],
            "replay_failed",
        )

    def test_sigkill_137_alone_is_never_cgroup_oom(self) -> None:
        for kw in [
            {"returncode": 137},
            {"returncode": -9},
            {"returncode": -9, "signal_num": 9},
            {"returncode": 137, "structured_flags": {"oom_killed": True}},
            {"returncode": 1, "structured_flags": {"oom_killed": True}},
        ]:
            with self.subTest(kw=kw):
                res = runner.classify_outcome(**kw)
                self.assertEqual(res["reason"], "unknown_termination")
                self.assertFalse(res["confirmed_single_run_oom"])
                self.assertFalse(res["triggers_oom_cooldown"])
                self.assertTrue(res["needs_verification"])

    def test_retry_disposition_distinguishes_cases(self) -> None:
        recovered = runner.classify_retry_disposition(
            [
                {"reason": "cgroup_oom", "phase": "compile", "concurrency": 4, "confirmed_single_run_oom": False},
                {"reason": "ok", "phase": "compile", "concurrency": 1},
            ]
        )
        self.assertEqual(recovered["disposition"], "backoff_recovered_no_cooldown")
        self.assertFalse(recovered["triggers_cooldown"])

        single_fail = runner.classify_retry_disposition(
            [{"reason": "cgroup_oom", "phase": "compile", "concurrency": 1, "confirmed_single_run_oom": True}]
        )
        self.assertEqual(single_fail["disposition"], "single_run_oom_cooldown_or_redirect")
        self.assertTrue(single_fail["triggers_cooldown"])

        replay_fail = runner.classify_retry_disposition(
            [{"reason": "replay_failed", "phase": "formal_replay", "concurrency": 1}]
        )
        self.assertEqual(replay_fail["disposition"], "replay_failure_separate_from_compile")
        self.assertFalse(replay_fail["triggers_cooldown"])


class TestRunnerAndSchema(unittest.TestCase):
    def test_legacy_report_normalization(self) -> None:
        legacy = {
            "lean": "Lean (version 4.36.0)",
            "platform": "linux",
            "start": 0,
            "count": 8,
            "chunk": 4,
            "samples": [
                {"run": 1, "variant": "Whole", "peak_mib": 100.0, "seconds": 1.2},
                {"run": 1, "variant": "Split", "peak_mib": 90.0, "seconds": 1.1},
            ],
            "median_peak_mib": {"Whole": 100.0, "Split": 90.0},
            "custom_note": "keep-me",
        }
        norm = schema.normalize_legacy_report(legacy)
        self.assertEqual(norm["schema_version"], schema.SCHEMA_VERSION)
        self.assertEqual(norm["source_schema_version"], schema.LEGACY_SCHEMA_VERSION)
        self.assertEqual(norm["extra"]["custom_note"], "keep-me")
        # Missing breakdown fields must be None, never 0.
        mem = norm["samples"][0]["memory"]
        self.assertIsNone(mem["ram_anon_bytes"])
        self.assertIsNone(mem["swap_peak_bytes"])
        self.assertIsNone(mem["cgroup_ram_peak_bytes"])

    def test_isolated_runs_and_partial_failure_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            mock_fail = _make_mock_lean(bin_dir, "fail_whole")
            out = root / "exp"
            cp = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "leanmem.py"),
                    "--start", "0", "--count", "8", "--chunk", "4", "--runs", "2",
                    "--out", str(out),
                    "--lean", str(mock_fail),
                    "--storage-ref", "local-vault-id-123",
                ],
                capture_output=True,
                text=True,
                cwd=str(REPO_ROOT),
            )
            # Non-zero exit because Whole failed.
            self.assertNotEqual(cp.returncode, 0)
            report = json.loads((out / "report.json").read_text(encoding="utf-8"))
            summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(report["schema_version"], schema.SCHEMA_VERSION)
            self.assertTrue(report["partial_failure"])
            # Sibling variant (Split) still ran in both runs (4 attempts total).
            self.assertEqual(len(report["samples"]), 4)
            self.assertEqual(report["counts"]["by_variant"]["Split"]["ok"], 2)
            self.assertEqual(report["counts"]["by_variant"]["Whole"]["failed"], 2)
            # Per-run isolated directories and logs exist.
            for r in (1, 2):
                for v in ("Whole", "Split"):
                    self.assertTrue((out / "runs" / f"r{r:02d}_{v}" / f"{v}.log").is_file())
                    self.assertTrue((out / "runs" / f"r{r:02d}_{v}" / "attempt.json").is_file())
            # Failed sample is never 0 MiB; Whole median is None (not 0).
            for s in report["samples"]:
                if not s["ok"]:
                    self.assertNotEqual(s["peak_mib"], 0)
                    self.assertNotEqual(s["peak_mib"], 0.0)
            self.assertIsNone(report["median_peak_mib"]["Whole"])
            # Storage pointer kept separate from shareable summary, and NO host absolute paths!
            self.assertTrue((out / "local_manifest.json").is_file())
            self.assertNotIn("storage_location", json.dumps(summary))
            self.assertEqual(schema.find_absolute_host_paths(summary), [])
            self.assertEqual(schema.find_absolute_host_paths(report), [])

    def test_timeout_cleans_up_grandchild_process(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            pid_file = root / "grandchild.pid"
            spawner = root / "spawn_child.py"
            spawner.write_text(
                f"""
import pathlib, subprocess, sys, time
p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
pathlib.Path({str(pid_file)!r}).write_text(str(p.pid), encoding="utf-8")
time.sleep(30)
""".lstrip(),
                encoding="utf-8",
            )
            res = runner.run_command_measured(
                [sys.executable, str(spawner)],
                cwd=root,
                log_path=root / "run.log",
                out_dir=root,
                timeout=0.8,
            )
            self.assertEqual(res["status"], "wall_timeout")
            self.assertTrue(res["timed_out"])
            self.assertFalse(res["ok"])
            self.assertNotEqual(res["peak_mib"], 0.0)
            if pid_file.is_file():
                gpid = int(pid_file.read_text(encoding="utf-8").strip())
                time.sleep(0.2)
                if os.name == "nt":
                    chk = subprocess.run(["tasklist", "/FI", f"PID eq {gpid}"], capture_output=True, text=True)
                    self.assertNotIn(str(gpid), chk.stdout)
                else:
                    with self.assertRaises(OSError):
                        os.kill(gpid, 0)


if __name__ == "__main__":
    unittest.main()
