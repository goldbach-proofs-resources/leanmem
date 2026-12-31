"""Tests for goldbach-ci metrics report & anonymized fixtures (#11)."""

from __future__ import annotations

import pathlib
import sys
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from leanmem_pkg import metrics_report  # noqa: E402

FIX_DIR = REPO_ROOT / "tests" / "fixtures" / "metrics"


class TestMetricsReport(unittest.TestCase):
    def test_pagination_dedup_and_first_vs_repeat_failures(self) -> None:
        raw = metrics_report.load_records_from_files(
            [FIX_DIR / "repeat_submissions_page1.json", FIX_DIR / "repeat_submissions_page2.json"]
        )
        rep = metrics_report.summarize_metrics(raw)
        self.assertEqual(rep["deduplication"]["raw_records"], 4)
        self.assertEqual(rep["deduplication"]["duplicates_dropped"], 1)
        self.assertEqual(rep["deduplication"]["unique_records"], 3)
        self.assertEqual(rep["totals"]["attempts"], 3)
        self.assertEqual(rep["totals"]["unique_task_ids"], 1)
        self.assertEqual(rep["totals"]["first_failures"], 1)
        self.assertEqual(rep["totals"]["repeat_failures"], 1)
        self.assertEqual(rep["totals"]["first_failures_by_input"], 1)
        self.assertEqual(rep["totals"]["repeat_failures_by_input"], 1)
        self.assertEqual(rep["by_category"]["kernel_oom"], 2)
        self.assertEqual(rep["by_category"]["ok"], 1)
        self.assertEqual(rep["backoff"]["compile_backoff_steps_sum"], 4)

    def test_in_progress_jobs_are_neither_failures_nor_completed(self) -> None:
        shared = {"task_id": "T1", "input_digest": "sha-synthetic"}
        rows = [
            {**shared, "job_id": "q", "status": "queued", "phase": "queued"},
            {**shared, "job_id": "c", "status": "running", "phase": "compiling"},
            {**shared, "job_id": "r", "status": "running", "phase": "replaying"},
            {**shared, "job_id": "x", "status": "cancelled"},
            {**shared, "job_id": "a", "status": "accepted", "phase": "completed"},
            {**shared, "job_id": "f", "status": "rejected", "failure_phase": "replaying"},
        ]
        report = metrics_report.summarize_metrics(rows, denominator="completed", include_records=True)
        self.assertEqual(report["denominator"]["count"], 2)
        self.assertEqual(report["totals"]["attempts"], 6)
        self.assertEqual(report["totals"]["failed_attempts"], 1)
        self.assertEqual(report["totals"]["repeat_failures_by_input"], 0)
        self.assertEqual(report["by_failure_phase"], {"replaying": 1})
        self.assertEqual(report["by_category"]["in_progress"], 3)
        self.assertEqual(report["by_category"]["cancelled"], 1)
        self.assertEqual(report["by_category"]["compile_error"], 0)
        self.assertEqual(report["by_category"]["replay_failed"], 1)
        self.assertEqual(report["totals"]["needs_verification"], 0)
        for rec in report["records"]:
            if rec["job_id"] in ("q", "c", "r"):
                self.assertFalse(rec["is_failure"])
                self.assertIsNone(rec["failure_phase"])

        active = metrics_report.summarize_metrics(rows[:3])
        self.assertEqual(active["denominator"]["count"], 3)
        self.assertEqual(active["totals"]["failed_unique_task_ids"], 0)
        self.assertEqual(active["by_failure_phase"], {})

    def test_live_snapshot_can_be_superseded_by_a_finished_job(self) -> None:
        live = {
            "job_id": "retry",
            "status": "pending",
            "created_at": "2026-01-15T10:00:00Z",
            "metrics": {"confirmed_single_oom": True, "memory_events_delta": {"oom_kill": 1}},
        }
        report = metrics_report.summarize_metrics([live], denominator="completed")
        self.assertEqual(report["denominator"]["count"], 0)
        self.assertEqual(report["totals"]["in_progress_attempts"], 1)
        self.assertEqual(report["totals"]["confirmed_single_oom_attempts"], 0)
        self.assertEqual(report["by_category"]["kernel_oom"], 0)

        finished = {"job_id": "retry", "status": "accepted", "finished_at": "2026-01-15T10:01:00Z"}
        report = metrics_report.summarize_metrics([finished, live], denominator="completed")
        self.assertEqual(report["denominator"]["count"], 1)
        self.assertEqual(report["totals"]["in_progress_attempts"], 0)
        self.assertEqual(report["by_category"]["ok"], 1)

    def test_terminal_snapshot_wins_tied_or_missing_times_in_either_order(self) -> None:
        for clock in ({"created_at": "2026-01-15T10:00:00Z"}, {}):
            base = {"job_id": "same-job", **clock}
            live = {**base, "status": "running", "phase": "compiling", "worker_id": "w1"}
            for status in ("accepted", "rejected", "error", "cancelled"):
                done = {**base, "status": status}
                for rows in ([live, done], [done, live]):
                    with self.subTest(clock=clock, status=status, first=rows[0]["status"]):
                        report = metrics_report.summarize_metrics(rows, denominator="completed")
                        self.assertEqual(report["by_status"], {status: 1})
                        self.assertEqual(report["deduplication"]["duplicates_dropped"], 1)
                        self.assertEqual(report["denominator"]["count"], int(status != "cancelled"))
                        self.assertEqual(report["totals"]["failed_attempts"], int(status in ("rejected", "error")))

    def test_dedup_prefers_newer_time_then_retry_then_terminal_then_detail(self) -> None:
        base = {"job_id": "retry", "started_at": "2026-01-15T10:00:00Z"}
        old = {**base, "status": "error", "attempt": 1, "error_code": "compile_error"}
        retry = {**base, "status": "running", "attempt": 2}
        done = {**base, "status": "accepted", "attempt": 2}
        for preferred, other in (
            ({**base, "status": "queued", "started_at": "2026-01-15T10:01:00Z"}, old),
            (retry, old),
            (done, retry),
            ({**done, "metrics": {"compile_peak_ram_mb": 1}}, done),
            ({"id": "retry", "outcome": "accepted", "started_at": base["started_at"]}, retry),
        ):
            for rows in ([preferred, other], [other, preferred]):
                with self.subTest(rows=rows):
                    self.assertEqual(metrics_report.deduplicate_by_job_id(rows), ([preferred], 1, 0))

    def test_separates_failure_categories_and_unverified_oom(self) -> None:
        files = sorted(FIX_DIR.glob("*.json"))
        raw = metrics_report.load_records_from_files(files)
        rep = metrics_report.summarize_metrics(raw, include_records=True)
        # 1 + 1 + 2 + (4 - 1 dedup) + 5 = 12 unique records
        self.assertEqual(rep["totals"]["attempts"], 12)
        cats = rep["by_category"]
        self.assertEqual(cats["kernel_oom"], 3)
        self.assertEqual(cats["zram_thrash_abort"], 1)
        self.assertEqual(cats["lean_mem_exception"], 1)
        self.assertEqual(cats["compile_timeout"], 1)
        self.assertEqual(cats["replay_timeout"], 1)
        self.assertEqual(cats["cancelled"], 1)
        self.assertEqual(cats["unverified_oom_flag"], 1)
        self.assertEqual(cats["ok"], 3)

        # Compile-low / replay-high counted only where both phase peaks exist.
        self.assertEqual(rep["phase_peaks"]["compile_low_replay_high"], 1)
        self.assertEqual(rep["phase_peaks"]["replay_timeout_without_mem_evidence"], 1)
        self.assertGreater(rep["phase_peaks"]["missing_phase_peak"], 0)

        # Old schema record: peak_ram_mb must NOT be copied into compile/replay phase peaks.
        by_id = {r["job_id"]: r for r in rep["records"]}
        old = by_id["job-syn-301"]
        self.assertIsNone(old["compile_peak_ram_mb"])
        self.assertIsNone(old["replay_peak_ram_mb"])
        self.assertTrue(old["missing_phase_peak"])
        self.assertEqual(old["unknown_fields"], {"legacy_queue_tag": "batch-a"})
        self.assertEqual(old["category"], "unverified_oom_flag")

        # #8 incremental telemetry captured on job-syn-101.
        v8 = by_id["job-syn-101"]["telemetry_v8"]
        self.assertEqual(v8["anon_bytes"], 13631488000)
        self.assertEqual(v8["psi_full_delta_us"], 150000)

    def test_window_filtering_and_rejected_subset_warning(self) -> None:
        raw = metrics_report.load_records_from_files(sorted(FIX_DIR.glob("*.json")))
        rep = metrics_report.summarize_metrics(
            raw,
            since="2026-01-15T12:00:00Z",
            until="2026-01-15T12:03:00Z",
            denominator="rejected_subset",
        )
        self.assertEqual(rep["totals"]["attempts"], 4)
        self.assertEqual(rep["denominator"]["kind"], "rejected_subset")
        self.assertTrue(any("rejected subset" in w for w in rep["warnings"]))

    def test_goldbach_ci_error_codes_and_host_anonymization(self) -> None:
        rows = [
            {"job_id": "a1", "task_id": "T1", "status": "rejected", "error_code": "oom_killed", "worker_id": "w-alpha"},
            {
                "job_id": "a2",
                "task_id": "T2",
                "status": "rejected",
                "error_code": "oom_killed",
                "memory_events_delta": {"oom_kill": 1},
                "worker_id": "w-beta",
            },
            {"job_id": "a3", "task_id": "T3", "status": "rejected", "error_code": "compile_error", "worker_id": "w-alpha"},
            {"job_id": "a4", "task_id": "T4", "status": "rejected", "error_code": "replay_timeout", "worker_id": "w-beta"},
            {"job_id": "a5", "task_id": "T5", "status": "rejected", "error_code": "verification_failed", "worker_id": "w-beta"},
        ]
        rep = metrics_report.summarize_metrics(rows)
        self.assertEqual(rep["by_category"]["unverified_oom_flag"], 1)
        self.assertEqual(rep["by_category"]["kernel_oom"], 1)
        self.assertEqual(rep["by_category"]["compile_error"], 1)
        self.assertEqual(rep["by_category"]["replay_timeout"], 1)
        self.assertEqual(rep["by_category"]["replay_failed"], 1)

    def test_pr164_fields_cancelled_exclusion_missing_digest_and_anonymize(self) -> None:
        import contextlib
        import io
        import json
        import tempfile

        rows = [
            {
                "job_id": "p1",
                "task_id": "T1",
                "status": "rejected",
                "phase": "completed",
                "worker_id": "alpha-node",
                "bundle_sha256": "sha-aaa",
                "submitter": "secret-alice",
                "archive_pr_url": "https://github.com/org/repo/pull/999",
                "metrics": {
                    "failure_phase": "compiling",
                    "failure_category": "cgroup_oom",
                    "confirmed_single_oom": True,
                    "compile_peak_ram_mb": 100.0,
                    "replay_peak_ram_mb": 10.0,
                    "peak_anon_mb": 2.0,
                    "peak_file_mb": 1.0,
                    "pswpin_delta": 4,
                    "pswpout_delta": 8,
                    "refault_anon_delta": 2,
                    "refault_file_delta": 1,
                    "psi_full_delta_us": 500,
                    "memory_events_delta": {"oom_kill": 1},
                    "budget_wait_ms": 250,
                },
            },
            {
                "job_id": "p2",
                "task_id": "T1",
                "status": "cancelled",
                "worker_id": None,
                "bundle_sha256": "sha-aaa",
            },
            {
                "job_id": "p3",
                "task_id": "T2",
                "status": "timeout",
                "phase": "replaying",
                "worker_id": "zeta-node",
                "pswpout_delta": 12,
                "bundle_sha256": "sha-bbb",
            },
        ]
        rep = metrics_report.summarize_metrics(rows, include_records=True)
        self.assertEqual(rep["totals"]["failed_attempts"], 2)
        self.assertEqual(rep["totals"]["cancelled_attempts"], 1)
        self.assertEqual(rep["totals"]["confirmed_single_oom_attempts"], 1)
        self.assertEqual(rep["totals"]["unique_input_digests"], 2)
        self.assertEqual(rep["telemetry_v8_coverage"]["records_with_any_v8_field"], 2)
        self.assertEqual(rep["by_category"]["kernel_oom"], 1)
        self.assertEqual(rep["by_category"]["cancelled"], 1)
        self.assertEqual(rep["by_category"]["replay_timeout"], 1)
        self.assertEqual(rep["phase_peaks"]["replay_timeout_without_mem_evidence"], 0)
        by_id = {r["job_id"]: r for r in rep["records"]}
        self.assertEqual(by_id["p1"]["failure_phase"], "compiling")
        self.assertEqual(by_id["p1"]["telemetry_v8"]["anon_bytes"], 2 * 1024 * 1024)
        self.assertEqual(by_id["p1"]["telemetry_v8"]["file_bytes"], 1024 * 1024)
        self.assertEqual(by_id["p1"]["telemetry_v8"]["events_oom_kill"], 1)
        self.assertEqual(by_id["p1"]["telemetry_v8"]["budget_wait_ms"], 250)
        self.assertTrue(by_id["p1"]["confirmed_single_oom"])
        self.assertEqual(by_id["p3"]["failure_phase"], "replaying")

        # Missing input_digest across all failures yields None + warning (never duplicates task_id).
        no_digest = [
            {"job_id": "m1", "task_id": "T9", "status": "rejected", "error_code": "compile_error"},
            {"job_id": "m2", "task_id": "T9", "status": "rejected", "error_code": "compile_error"},
        ]
        rep_nd = metrics_report.summarize_metrics(no_digest)
        self.assertEqual(rep_nd["totals"]["unique_input_digests"], 0)
        self.assertEqual(rep_nd["totals"]["missing_input_digest_attempts"], 2)
        self.assertIsNone(rep_nd["totals"]["first_failures_by_input"])
        self.assertIsNone(rep_nd["totals"]["repeat_failures_by_input"])
        self.assertTrue(any("input_digest" in w for w in rep_nd["warnings"]))

        # CLI --anonymize-hosts produces contiguous worker IDs and strips sensitive fields.
        with tempfile.TemporaryDirectory() as tmp:
            in_path = pathlib.Path(tmp) / "rows.json"
            out_path = pathlib.Path(tmp) / "out.json"
            in_path.write_text(json.dumps(rows), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                rc = metrics_report.main([str(in_path), "--anonymize-hosts", "--include-records", "--out", str(out_path)])
            self.assertEqual(rc, 0)
            anon = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertEqual(list(anon["by_host"].keys()), ["worker-001", "worker-002", "unknown_host"])
        for rec in anon["records"]:
            self.assertNotIn("submitter", rec["unknown_fields"])
            self.assertNotIn("archive_pr_url", rec["unknown_fields"])


if __name__ == "__main__":
    unittest.main()
