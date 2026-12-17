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


if __name__ == "__main__":
    unittest.main()
