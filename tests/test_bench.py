"""Tests for benchmark manifests and paired statistics (#6)."""

from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from leanmem_pkg import bench  # noqa: E402


class TestBench(unittest.TestCase):
    def test_manifests_cover_required_categories(self) -> None:
        for tier in ("small", "medium", "heavy"):
            path = REPO_ROOT / "benchmarks" / "manifests" / f"{tier}.json"
            self.assertTrue(path.is_file(), f"missing {tier}.json")
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["tier"], tier)
            self.assertGreaterEqual(data["min_runs"], 5)
            cats = {c["category"] for c in data["cases"]}
            self.assertTrue({"import_only", "compute_heavy", "multi_decl"}.issubset(cats))

    def test_sample_report_paired_stats_exact(self) -> None:
        sample = json.loads((REPO_ROOT / "benchmarks" / "sample_report.json").read_text(encoding="utf-8"))
        summary = bench.summarize_paired(sample)
        self.assertEqual(summary["warmup"]["warmup_runs"], 1)
        self.assertEqual(summary["warmup"]["discarded_samples"], 2)
        self.assertEqual(summary["paired_count"], 5)
        self.assertEqual(summary["unpaired_count"], 0)
        self.assertTrue(summary["meets_min_paired_runs"])
        # Peak deltas: -50, -46, -48, -48, -48 -> sorted [-50, -48, -48, -48, -46], median -48, IQR 0
        self.assertEqual(summary["paired_peak_delta_mib"]["median"], -48.0)
        self.assertEqual(summary["paired_peak_delta_mib"]["iqr"], 0.0)
        self.assertAlmostEqual(summary["paired_peak_delta_mib"]["stdev"], 1.414, places=3)
        self.assertFalse(summary["peak_regression_detected"])

    def test_regression_and_one_sided_failure(self) -> None:
        report = {
            "schema_version": "2.0.0",
            "warmup_runs": 1,
            "samples": [
                # Warmup (discarded)
                {"run": 1, "variant": "Whole", "ok": True, "status": "ok", "peak_mib": 500.0, "seconds": 5.0},
                {"run": 1, "variant": "Split", "ok": True, "status": "ok", "peak_mib": 100.0, "seconds": 1.0},
                # Regression pairs (+10, +20, +30)
                {"run": 2, "variant": "Whole", "ok": True, "status": "ok", "peak_mib": 100.0, "seconds": 1.0},
                {"run": 2, "variant": "Split", "ok": True, "status": "ok", "peak_mib": 110.0, "seconds": 1.2},
                {"run": 3, "variant": "Whole", "ok": True, "status": "ok", "peak_mib": 100.0, "seconds": 1.0},
                {"run": 3, "variant": "Split", "ok": True, "status": "ok", "peak_mib": 120.0, "seconds": 1.3},
                {"run": 4, "variant": "Whole", "ok": True, "status": "ok", "peak_mib": 100.0, "seconds": 1.0},
                {"run": 4, "variant": "Split", "ok": True, "status": "ok", "peak_mib": 130.0, "seconds": 1.4},
                # One-sided failure (Whole failed, Split passed)
                {"run": 5, "variant": "Whole", "ok": False, "status": "wall_timeout", "peak_mib": None, "seconds": 10.0},
                {"run": 5, "variant": "Split", "ok": True, "status": "ok", "peak_mib": 115.0, "seconds": 1.25},
                # Missing counterpart
                {"run": 6, "variant": "Whole", "ok": True, "status": "ok", "peak_mib": 100.0, "seconds": 1.0},
            ],
        }
        s = bench.summarize_paired(report)
        self.assertEqual(s["paired_count"], 3)
        self.assertEqual(s["unpaired_count"], 2)
        self.assertFalse(s["meets_min_paired_runs"])
        self.assertEqual(s["paired_peak_delta_mib"]["median"], 20.0)
        self.assertEqual(s["paired_peak_delta_mib"]["iqr"], 10.0)
        self.assertEqual(s["paired_peak_delta_mib"]["stdev"], 10.0)
        self.assertTrue(s["peak_regression_detected"])
        self.assertTrue(s["time_regression_detected"])
        self.assertEqual(s["failure_counts"]["baseline"], 1)
        self.assertEqual(s["failure_counts"]["candidate"], 0)
        self.assertEqual(s["failure_counts"]["by_reason"], {"wall_timeout": 1})
        reasons = {u["run"]: u["reason"] for u in s["unpaired_failures"]}
        self.assertEqual(reasons, {5: "one_sided_failure", 6: "missing_counterpart"})

    def test_run_manifest_alternates_order(self) -> None:
        seen = []

        def fake_measure(case_id, variant, run_idx, sfile, lfile):
            seen.append((case_id, run_idx, variant))
            return {"ok": True, "status": "ok", "peak_mib": 200.0 if variant == "Whole" else 180.0, "seconds": 1.0}

        with tempfile.TemporaryDirectory() as td:
            res = bench.run_manifest(
                REPO_ROOT / "benchmarks" / "manifests" / "small.json",
                pathlib.Path(td) / "out",
                runs=2,
                warmup=1,
                measure_fn=fake_measure,
            )
            self.assertEqual(res["overall"]["paired_count"], 6)  # 3 cases * 2 measured runs
            first_case = [(r, v) for c, r, v in seen if c == "import_only_init"]
            self.assertEqual(
                first_case,
                [(1, "Whole"), (1, "Split"), (2, "Split"), (2, "Whole"), (3, "Whole"), (3, "Split")],
            )


if __name__ == "__main__":
    unittest.main()
