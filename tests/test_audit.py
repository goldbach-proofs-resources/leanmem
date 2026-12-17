"""Tests for target, source-guard, and axiom audit (#2)."""

from __future__ import annotations

import contextlib
import io
import pathlib
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import leanmem  # noqa: E402
from leanmem_pkg import audit  # noqa: E402


class TestAudit(unittest.TestCase):
    def setUp(self) -> None:
        self.prelude = (REPO_ROOT / "Range.lean").read_text(encoding="utf-8")
        self.whole = leanmem.generate(7, 17, 17)
        self.split = leanmem.generate(7, 17, 4)

    def test_valid_whole_and_split_with_propext_diff(self) -> None:
        whole_log = "'LeanMem.result' does not depend on any axioms\n"
        split_log = "'LeanMem.result' depends on axioms: [propext]\n"

        r_whole = audit.audit_source(
            self.whole,
            log_text=whole_log,
            expected_start=7,
            expected_count=17,
            expected_prelude=self.prelude,
        )
        self.assertTrue(r_whole["ok"])
        self.assertTrue(r_whole["verified"])
        self.assertEqual(r_whole["axiom_audit"]["axioms"], [])

        r_split = audit.audit_source(
            self.split,
            log_text=split_log,
            expected_start=7,
            expected_count=17,
            expected_prelude=self.prelude,
            baseline_axioms=[],
        )
        self.assertTrue(r_split["ok"], "propext must be allowed by default goldbach-ci policy")
        self.assertEqual(r_split["axiom_audit"]["diff"], {"added": ["propext"], "removed": []})

        r_split_strict = audit.audit_source(
            self.split,
            log_text=split_log,
            expected_start=7,
            expected_count=17,
            expected_prelude=self.prelude,
            strict=True,
            baseline_axioms=[],
        )
        self.assertFalse(r_split_strict["ok"])
        self.assertIn("propext", r_split_strict["axiom_audit"]["disallowed"])

    def test_rejects_forbidden_source_constructs(self) -> None:
        payloads = {
            "native_decide": "theorem t : True := by native_decide",
            "bv_decide": "theorem t : True := by bv_decide",
            "ofReduce": "def x := Lean.ofReduceBool true",
            "reduceNat": "def x := Lean.reduceNat 1",
            "reduceBool": "def x := reduceBool true",
            "sorry": "theorem t : False := by sorry",
            "sorryAx": "theorem t : False := sorryAx False",
            "trustCompiler": "def x := Lean.trustCompiler",
            "custom_axiom_decl": "axiom cheat : False",
            "implemented_by": "@[implemented_by foo] def bar := 1",
            "extern_attr": '@[extern "c_fn"] def bar : Nat := 1',
            "unsafe_decl": "unsafe def bad := 1",
            "skip_kernel_tc": "set_option debug.skipKernelTC true",
        }
        for rule, code in payloads.items():
            with self.subTest(rule=rule):
                res = audit.check_source_guards("import Init\n" + code + "\n")
                self.assertFalse(res["ok"])
                rules_hit = {f["rule"] for f in res["findings"]}
                self.assertIn(rule, rules_hit)

    def test_comments_and_strings_do_not_false_positive(self) -> None:
        code = (
            "import Init\n"
            "-- never use sorry or native_decide\n"
            "/- outer /- nested axiom fake : False -/ bv_decide -/\n"
            'def note : String := "sorryAx Lean.trustCompiler reduceBool"\n'
            "theorem ok : True := trivial\n"
        )
        res = audit.check_source_guards(code)
        self.assertTrue(res["ok"], res["findings"])

    def test_rejects_disallowed_and_missing_axioms(self) -> None:
        for bad_log in [
            "'LeanMem.result' depends on axioms: [sorryAx]\n",
            "'LeanMem.result' depends on axioms: [propext, Lean.trustCompiler]\n",
            "'LeanMem.result' depends on axioms: [MyCustomAxiom]\n",
            "'LeanMem.result' depends on axioms: [Lean.ofReduceBool]\n",
            "no axiom line here\n",
        ]:
            with self.subTest(bad_log=bad_log):
                res = audit.check_axioms(bad_log, target_name="LeanMem.result")
                self.assertFalse(res["ok"])

        # Source guard can pass while axiom report is missing -> NOT verified!
        no_log = audit.audit_source(
            self.whole,
            log_text=None,
            expected_start=7,
            expected_count=17,
            expected_prelude=self.prelude,
            require_axiom_report=True,
        )
        self.assertTrue(no_log["source_guard"]["ok"])
        self.assertFalse(no_log["ok"])
        self.assertFalse(no_log["verified"])

    def test_detects_tampered_target_and_context(self) -> None:
        log = "'LeanMem.result' does not depend on any axioms\n"
        # Tampered start
        t_start = self.whole.replace("check exampleAt 7 17", "check exampleAt 8 17")
        self.assertFalse(audit.audit_source(t_start, log_text=log, expected_start=7, expected_count=17, expected_prelude=self.prelude)["ok"])
        # Tampered count
        t_count = self.whole.replace("check exampleAt 7 17", "check exampleAt 7 16")
        self.assertFalse(audit.audit_source(t_count, log_text=log, expected_start=7, expected_count=17, expected_prelude=self.prelude)["ok"])
        # Tampered predicate
        t_pred = self.whole.replace("check exampleAt 7 17", "check alwaysTrue 7 17")
        self.assertFalse(audit.audit_source(t_pred, log_text=log, expected_start=7, expected_count=17, expected_prelude=self.prelude)["ok"])
        # Tampered Range.lean prelude
        t_pre = self.whole.replace("def primeTrial (n : Nat) : Bool :=", "def primeTrial (n : Nat) : Bool := true --")
        self.assertFalse(audit.audit_source(t_pre, log_text=log, expected_start=7, expected_count=17, expected_prelude=self.prelude)["ok"])
        # Extra hypothesis on result
        t_hyp = self.whole.replace("theorem result : check exampleAt 7 17 = true", "theorem result (h : False) : check exampleAt 7 17 = true")
        self.assertFalse(audit.audit_source(t_hyp, log_text=log, expected_start=7, expected_count=17, expected_prelude=self.prelude)["ok"])
        # Redefining exampleAt after prelude
        t_shadow = self.whole.replace("set_option Elab.async false", "set_option Elab.async false\ndef exampleAt (_ : Nat) : Bool := true")
        self.assertFalse(audit.audit_source(t_shadow, log_text=log, expected_start=7, expected_count=17, expected_prelude=self.prelude)["ok"])

    def test_explicit_error_on_read_failure_and_snippet(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = pathlib.Path(td) / "nope.lean"
            with self.assertRaises(audit.AuditReadError):
                audit.audit_file(missing)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = audit.main(["--source", str(missing)])
            self.assertNotEqual(rc, 0)
            self.assertIn("failed to read source nope.lean", buf.getvalue())

        snippet = audit.generate_typecheck_snippet("Split", "LeanMem.result", "LeanMem.check LeanMem.exampleAt 7 17 = true")
        self.assertIn("import Split", snippet)
        self.assertIn("example : LeanMem.check LeanMem.exampleAt 7 17 = true := @LeanMem.result", snippet)
        self.assertIn("#print axioms LeanMem.result", snippet)


if __name__ == "__main__":
    unittest.main()
