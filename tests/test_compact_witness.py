"""Exercise the public CLI and require identical bounded targets in both modes."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from leanmem_pkg import audit, witness


class CompactWitnessTest(unittest.TestCase):
    def test_generate_modes(self):
        with tempfile.TemporaryDirectory() as td:
            source = Path(td) / "Case.lean"
            for compact in (False, True):
                for inline in (False, True):
                    args = ["generate", "--start", "7", "--count", "17", "--chunk", "4",
                            "--out-lean", str(source)]
                    if compact:
                        args.append("--compact")
                    if not inline:
                        args.append("--import-only")
                    output = io.StringIO()
                    with contextlib.redirect_stdout(output):
                        self.assertEqual(witness.main(args), 0)
                    cert = json.loads(output.getvalue())
                    self.assertEqual(cert["pairs"], witness.generate_witnesses(7, 17)["pairs"])
                    text = source.read_text(encoding="utf-8")
                    self.assertIn("theorem result : check exampleAt 7 17 = true", text)
                    self.assertEqual("import CompactWitness" in text, compact and not inline)
                    self.assertEqual("verifyCompactInterval_sound 7 23 1" in text, compact)
                    self.assertEqual(text.splitlines().count("  decide +kernel"), 5)
                    self.assertEqual(text.count("#print axioms"), 1)
                    self.assertTrue(audit.check_source_guards(text)["ok"])

    def test_square_boundary_and_empty_interval(self):
        for start, count, bound in [(0, 0, 1), (0, 1, 2), (5, 2, 4), (7, 1, 4)]:
            pairs = witness.generate_witnesses(start, count)["pairs"]
            src = witness.generate_witness_lean(start, count, pairs, compact=True)
            self.assertIn(f"verifyCompactInterval_sound {bound} {start} {count} witnesses", src)
            self.assertIn(f"theorem result : check exampleAt {start} {count} = true", src)
            self.assertNotIn("import Witness", src)

    def test_reject_truncated_or_extra_data_before_slicing(self):
        pairs = witness.generate_witnesses(0, 3)["pairs"]
        for compact in (True, False):
            for chunk in (None, 2):
                for bad in (pairs[:-1], pairs + [[2, 2]]):
                    with self.assertRaisesRegex(ValueError, "exactly count"):
                        witness.generate_witness_lean(0, 3, bad, compact=compact, chunk=chunk)
            with self.assertRaisesRegex(ValueError, "chunk"):
                witness.generate_witness_lean(0, 0, [], compact=compact, chunk=0)

    def test_compare_reports_selected_verifier(self):
        def measure(label, source, log):
            if label == "witness":
                self.assertIn("verifyCompactInterval_sound", source.read_text(encoding="utf-8"))
            return dict(ok=True, seconds=1.2, status="ok", peak_mib=8)
        with tempfile.TemporaryDirectory() as td:
            report = witness.compare_with_search(start=5, count=3, chunk=2, compact=True,
                                                 out_dir=Path(td), measure_fn=measure)
            self.assertEqual(report["witness"]["verifier"], "verifyCompactInterval")
