"""Tests for empty-body import baseline and rough-estimate diffs (#7)."""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from leanmem_pkg import import_baseline  # noqa: E402


class TestImportBaseline(unittest.TestCase):
    def test_extract_empty_import_body(self) -> None:
        src = "-- header\nimport Init\nimport Range\n\nnamespace Foo\ndef x := 1\nend Foo\n"
        self.assertEqual(import_baseline.extract_empty_import_body(src), "-- header\nimport Init\nimport Range\n")

    def test_fixtures_exist(self) -> None:
        base = REPO_ROOT / "benchmarks" / "imports"
        for name in ("empty_init.lean", "defs_init.lean", "proof_init.lean", "empty_mathlib.lean"):
            self.assertTrue((base / name).is_file())

    def test_negative_diff_allowed_and_mathlib_skipped(self) -> None:
        base = REPO_ROOT / "benchmarks" / "imports"

        def fake_measure(label, src, log):
            if label == "empty":
                return {
                    "ok": True,
                    "status": "ok",
                    "seconds": 0.5,
                    "peak_mib": 150.0,
                    "memory": {"ram_anon_bytes": 1000, "ram_file_bytes": 500, "swap_peak_bytes": 0, "peak_rss_bytes": 150 * 1024 * 1024},
                }
            if label == "defs":
                # Slightly lower peak -> negative diff must be preserved!
                return {
                    "ok": True,
                    "status": "ok",
                    "seconds": 0.55,
                    "peak_mib": 145.5,
                    "memory": {"ram_anon_bytes": 900, "ram_file_bytes": 520, "swap_peak_bytes": 0, "peak_rss_bytes": 145 * 1024 * 1024},
                }
            if label == "proof":
                return {
                    "ok": True,
                    "status": "ok",
                    "seconds": 0.8,
                    "peak_mib": 162.0,
                    "memory": {"ram_anon_bytes": 1400, "ram_file_bytes": 550, "swap_peak_bytes": 16, "peak_rss_bytes": 162 * 1024 * 1024},
                }
            log.write_text("error: unknown module prefix 'Mathlib'\n", encoding="utf-8")
            return {"ok": False, "status": "compile_error", "seconds": 0.1, "peak_mib": None}

        with tempfile.TemporaryDirectory() as td:
            rep = import_baseline.run_import_baseline(
                empty_path=base / "empty_init.lean",
                defs_path=base / "defs_init.lean",
                proof_path=base / "proof_init.lean",
                mathlib_path=base / "empty_mathlib.lean",
                out_dir=pathlib.Path(td) / "out",
                measure_fn=fake_measure,
            )
            d_defs = rep["diffs"]["defs_minus_empty"]
            self.assertTrue(d_defs["is_rough_estimate"])
            self.assertEqual(d_defs["peak_mib_delta"], -4.5)
            self.assertIn("Rough estimate", d_defs["note"])
            self.assertEqual(rep["diffs"]["proof_minus_empty"]["peak_mib_delta"], 12.0)
            self.assertEqual(rep["entries"]["mathlib"]["status"], "skipped")
            self.assertEqual(rep["entries"]["mathlib"]["skipped_reason"], "mathlib_unavailable")
            self.assertIsNone(rep["entries"]["mathlib"]["peak_mib"])


if __name__ == "__main__":
    unittest.main()
