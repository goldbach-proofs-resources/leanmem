"""Tests for RangeSpec (#12), author templates, negative fixtures, and selfcheck (#14)."""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from leanmem_pkg import audit, selfcheck  # noqa: E402


class TestSpecsAndTemplates(unittest.TestCase):
    def test_range_preserved_and_rangespec_clean(self) -> None:
        range_src = (REPO_ROOT / "Range.lean").read_text(encoding="utf-8")
        for sym in ("def check ", "theorem check_add ", "theorem join ", "def primeTrial ", "def exampleAt "):
            self.assertIn(sym, range_src)

        spec_src = (REPO_ROOT / "RangeSpec.lean").read_text(encoding="utf-8")
        self.assertIn("import Init", spec_src)
        self.assertIn("import Range", spec_src)
        self.assertNotIn("import Mathlib", spec_src)
        self.assertIn("theorem check_eq_true_iff", spec_src)
        self.assertIn("check p s n = true ↔ ∀ i : Nat, i < n → p (s + i) = true", spec_src)
        self.assertIn("#print axioms check_eq_true_iff", spec_src)
        self.assertTrue(audit.check_source_guards(spec_src)["ok"])

    def test_templates_and_negative_fixtures_exist_and_guard_clean(self) -> None:
        interval = (REPO_ROOT / "templates" / "IntervalTemplate.lean").read_text(encoding="utf-8")
        self.assertIn("import Init", interval)
        self.assertIn("intervalAll_merge", interval)
        self.assertIn("#print axioms combined", interval)
        self.assertTrue(audit.check_source_guards(interval)["ok"])

        cont = (REPO_ROOT / "templates" / "ContinuationTemplate.lean").read_text(encoding="utf-8")
        self.assertIn("structure State", cont)
        self.assertIn("def Inv", cont)
        self.assertIn("theorem Steps.trans", cont)
        self.assertIn("#print axioms final_state", cont)
        self.assertIn("#print axioms final_inv", cont)
        self.assertTrue(audit.check_source_guards(cont)["ok"])

        # Negative fixtures use no sorry/axiom; they are rejected by Lean's type checker.
        wrong_b = (REPO_ROOT / "templates" / "negative" / "WrongBoundary.lean").read_text(encoding="utf-8")
        forged = (REPO_ROOT / "templates" / "negative" / "ForgedState.lean").read_text(encoding="utf-8")
        self.assertTrue(audit.check_source_guards(wrong_b)["ok"])
        self.assertTrue(audit.check_source_guards(forged)["ok"])
        self.assertIn("bad_combined", wrong_b)
        self.assertIn("bad_forged_join", forged)

        guide = (REPO_ROOT / "docs" / "AUTHOR-GUIDE.md").read_text(encoding="utf-8")
        self.assertIn("IntervalTemplate.lean", guide)
        self.assertIn("ContinuationTemplate.lean", guide)
        self.assertIn("-M", guide)

    def test_selfcheck_outputs_required_fields_and_caveat(self) -> None:
        src = REPO_ROOT / "templates" / "ContinuationTemplate.lean"

        def fake_run(cmd, local_src, log_path):
            self.assertIn("-j1", cmd)
            self.assertIn("-M", cmd)
            log_path.write_text(
                "'ContinuationTemplate.final_state' does not depend on any axioms\n"
                "'ContinuationTemplate.final_inv' does not depend on any axioms\n",
                encoding="utf-8",
            )
            return {"ok": True, "status": "ok", "peak_mib": 140.0, "seconds": 0.4}

        def fake_prof(k, sfile, lfile, extra, env):
            return {"ok": True, "status": "ok", "peak_mib": 100.0 + k * 5.0, "seconds": 0.1}

        with tempfile.TemporaryDirectory() as td:
            rep = selfcheck.run_selfcheck(
                src,
                pathlib.Path(td) / "sc",
                max_memory_mib=2048,
                timeout=60.0,
                run_profile=True,
                lean_version_override="Lean (version 4.36.0, mock)",
                measure_fn=fake_run,
                profile_measure_fn=fake_prof,
            )
            self.assertTrue(rep["ok"])
            self.assertTrue(rep["audit_ok"])
            self.assertEqual(rep["threads"], 1)
            self.assertEqual(rep["max_memory_mib"], 2048)
            self.assertIn("-j1", rep["reproducible_command"])
            self.assertIn("-M 2048", rep["reproducible_command"])
            self.assertIsNotNone(rep["heaviest_decl_hint"])
            self.assertIn("RSS", rep["rss_vs_hard_limit_caveat"])
            self.assertIn("cgroup", rep["rss_vs_hard_limit_caveat"])


if __name__ == "__main__":
    unittest.main()
