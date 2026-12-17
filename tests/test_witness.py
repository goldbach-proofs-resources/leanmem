"""Tests for untrusted witness generator, soundness file, and negative fixtures (#15)."""

from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from leanmem_pkg import audit, witness  # noqa: E402

WIT_FIX = REPO_ROOT / "tests" / "fixtures" / "witness"


class TestWitness(unittest.TestCase):
    def test_witness_lean_source_guards_and_soundness_decl(self) -> None:
        src = (REPO_ROOT / "Witness.lean").read_text(encoding="utf-8")
        self.assertIn("import Init", src)
        self.assertNotIn("import Mathlib", src)
        self.assertIn("theorem verifyPair_sound", src)
        self.assertIn("theorem verifyInterval_sound", src)
        self.assertIn("Nat.Prime", src)
        self.assertTrue(audit.check_source_guards(src)["ok"])

    def test_generate_and_verify_positive(self) -> None:
        cert = witness.generate_witnesses(7, 17)
        self.assertFalse(cert["trusted"])
        self.assertEqual(len(cert["pairs"]), 17)
        self.assertGreater(cert["certificate_bytes"], 0)
        chk = witness.verify_witnesses_python(7, 17, cert["pairs"])
        self.assertTrue(chk["ok"], chk["errors"])
        self.assertFalse(chk["trusted"])

        # Both monolithic and chunked standalone Lean files pass source & target audit.
        for chunk in (None, 4):
            with self.subTest(chunk=chunk):
                lean_src = witness.generate_witness_lean(7, 17, cert["pairs"], chunk=chunk, standalone=True)
                self.assertIn("verifyInterval_sound", lean_src)
                self.assertIn("theorem result : check exampleAt 7 17 = true", lean_src)
                self.assertIn("#print axioms result", lean_src)
                self.assertNotIn("import Range\n", lean_src)
                self.assertNotIn("import Witness\n", lean_src)
                aud = audit.audit_source(
                    lean_src,
                    log_text="'LeanMem.result' depends on axioms: [propext]\n",
                    expected_start=7,
                    expected_count=17,
                )
                self.assertTrue(aud["ok"], aud["errors"])

    def test_negative_witness_fixtures_rejected(self) -> None:
        for fname in ("bad_pair.json", "fake_prime.json", "missing_entry.json", "reordered.json"):
            with self.subTest(fname=fname):
                data = json.loads((WIT_FIX / fname).read_text(encoding="utf-8"))
                chk = witness.verify_witnesses_python(data["start"], data["count"], data["pairs"])
                self.assertFalse(chk["ok"])
        for lname in ("BadPair.lean", "FakePrime.lean", "MissingEntry.lean", "Reordered.lean"):
            with self.subTest(lname=lname):
                p = WIT_FIX / lname
                self.assertTrue(p.is_file())
                self.assertTrue(audit.check_source_guards(p.read_text(encoding="utf-8"))["ok"])

    def test_compare_with_search_reports_metrics(self) -> None:
        def fake_measure(label, sfile, lfile):
            if label == "search":
                return {"ok": True, "status": "ok", "peak_mib": 250.0, "seconds": 1.2}
            return {"ok": True, "status": "ok", "peak_mib": 160.0, "seconds": 0.35}

        with tempfile.TemporaryDirectory() as td:
            rep = witness.compare_with_search(
                start=0,
                count=12,
                out_dir=pathlib.Path(td) / "cmp",
                measure_fn=fake_measure,
            )
            self.assertEqual(rep["search"]["peak_mib"], 250.0)
            self.assertEqual(rep["witness"]["peak_mib"], 160.0)
            self.assertEqual(rep["witness"]["check_seconds"], 0.35)
            self.assertGreaterEqual(rep["witness"]["end_to_end_seconds"], 0.35)
            self.assertGreater(rep["certificate_bytes"], 0)
            self.assertIn("Nat.Prime", rep["semantic_note"])


if __name__ == "__main__":
    unittest.main()
