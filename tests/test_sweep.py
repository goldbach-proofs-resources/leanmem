"""Tests for chunk-size sweep, Pareto frontier, and budget selection (#13)."""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from leanmem_pkg import sweep  # noqa: E402


class TestSweep(unittest.TestCase):
    def test_normalize_skips_equivalent_and_duplicate_chunks(self) -> None:
        eff, skipped = sweep.normalize_chunk_candidates(17, [1, 4, 4, 17, 32, 100])
        self.assertEqual(eff, [1, 4, 17])
        self.assertEqual(len(skipped), 3)
        reasons = [s["reason"] for s in skipped]
        self.assertIn("duplicate", reasons)
        self.assertIn("equivalent_to_monolithic", reasons)

        eff2, skipped2 = sweep.normalize_chunk_candidates(10, [20, 10, 5])
        self.assertEqual(eff2, [10, 5])
        self.assertEqual(len(skipped2), 2)

    def test_pareto_frontier_and_budget_selection(self) -> None:
        # count=17, chunks: 1 (slow, low peak), 4 (balanced), 8 (dominated by 4), 12 (timeout), 17 (fast, high peak), 32 (skipped)
        metrics = {
            1: {"ok": True, "status": "ok", "peak_mib": 120.0, "seconds": 5.0, "audit_ok": True, "olean_bytes": 9000},
            4: {"ok": True, "status": "ok", "peak_mib": 160.0, "seconds": 2.0, "audit_ok": True, "olean_bytes": 5000},
            8: {"ok": True, "status": "ok", "peak_mib": 190.0, "seconds": 2.5, "audit_ok": True, "olean_bytes": 4000},
            12: {"ok": False, "status": "wall_timeout", "peak_mib": None, "seconds": 30.0, "audit_ok": True},
            17: {"ok": True, "status": "ok", "peak_mib": 280.0, "seconds": 1.1, "audit_ok": True, "olean_bytes": 3000},
        }

        with tempfile.TemporaryDirectory() as td:
            rep = sweep.run_sweep(
                start=7,
                count=17,
                chunks=[1, 4, 8, 12, 17, 32],
                out_dir=pathlib.Path(td) / "s1",
                budget_mib=200.0,
                measure_fn=lambda chunk, r, src, log: dict(metrics[chunk]),
            )
            self.assertEqual(rep["effective_chunks"], [1, 4, 8, 12, 17])
            self.assertEqual(len(rep["skipped"]), 1)
            frontier_chunks = [f["chunk"] for f in rep["pareto_frontier"]]
            self.assertEqual(frontier_chunks, [1, 4, 17])
            # Within budget 200 MiB, chunk 4 is faster than chunk 1 and 8.
            self.assertTrue(rep["feasible"])
            self.assertEqual(rep["selected"]["chunk"], 4)

            by_chunk = {c["chunk"]: c for c in rep["candidates"]}
            self.assertIn("exceeds_budget_mib", by_chunk[17]["rejection_reason"])
            self.assertIn("wall_timeout", by_chunk[12]["rejection_reason"])
            self.assertTrue(by_chunk[4]["has_tail"])
            self.assertEqual(by_chunk[4]["tail_size"], 1)
            self.assertGreater(by_chunk[1]["decl_count"], by_chunk[17]["decl_count"])

            # Infeasible tight budget.
            rep_tight = sweep.run_sweep(
                start=7,
                count=17,
                chunks=[1, 4, 17],
                out_dir=pathlib.Path(td) / "s2",
                budget_mib=50.0,
                measure_fn=lambda chunk, r, src, log: dict(metrics[chunk]),
            )
            self.assertFalse(rep_tight["feasible"])
            self.assertIsNone(rep_tight["selected"])
            self.assertIn("No candidate chunk", rep_tight["message"])


if __name__ == "__main__":
    unittest.main()
