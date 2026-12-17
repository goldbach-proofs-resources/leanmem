"""Tests for leanmem.py chunked generator coverage and CLI validation (#1)."""

from __future__ import annotations

import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import leanmem  # noqa: E402

LEAF_RE = re.compile(
    r"^private theorem (part_(\d+)_(\d+)) : check exampleAt (\d+) (\d+) = true := by\n  decide \+kernel$",
    re.MULTILINE,
)
JOIN_RE = re.compile(
    r"^private theorem (part_(\d+)_(\d+)) : check exampleAt (\d+) (\d+) = true :=\n"
    r"  join exampleAt (\d+) (\d+) (\d+) (part_\d+_\d+) (part_\d+_\d+)$",
    re.MULTILINE,
)
RESULT_EXACT_RE = re.compile(
    r"^theorem result : check exampleAt (\d+) (\d+) = true := by\n  exact (part_\d+_\d+)$",
    re.MULTILINE,
)
RESULT_MONO_RE = re.compile(
    r"^theorem result : check exampleAt (\d+) (\d+) = true := by\n  decide \+kernel$",
    re.MULTILINE,
)


def parse_tree(source: str):
    leaves = {}
    for m in LEAF_RE.finditer(source):
        name, nlo, nn, tlo, tn = m.group(1), int(m.group(2)), int(m.group(3)), int(m.group(4)), int(m.group(5))
        assert (nlo, nn) == (tlo, tn)
        assert name not in leaves
        leaves[name] = (tlo, tn)

    joins = {}
    for m in JOIN_RE.finditer(source):
        name = m.group(1)
        nlo, nn, tlo, tn = int(m.group(2)), int(m.group(3)), int(m.group(4)), int(m.group(5))
        jlo, ja, jb = int(m.group(6)), int(m.group(7)), int(m.group(8))
        left, right = m.group(9), m.group(10)
        assert (nlo, nn) == (tlo, tn) == (jlo, ja + jb)
        assert name not in joins
        joins[name] = (jlo, ja, jb, left, right)

    return leaves, joins


def verify_interval_tree(test: unittest.TestCase, source: str, start: int, count: int, chunk: int) -> None:
    leaves, joins = parse_tree(source)
    if chunk >= count:
        test.assertEqual(leaves, {})
        test.assertEqual(joins, {})
        m = RESULT_MONO_RE.search(source)
        test.assertIsNotNone(m)
        test.assertEqual((int(m.group(1)), int(m.group(2))), (start, count))
        return

    m = RESULT_EXACT_RE.search(source)
    test.assertIsNotNone(m)
    test.assertEqual((int(m.group(1)), int(m.group(2))), (start, count))
    root_name = m.group(3)

    covered = []
    for lo, n in sorted(leaves.values()):
        test.assertGreaterEqual(n, 1)
        test.assertLessEqual(n, chunk)
        covered.extend(range(lo, lo + n))
    expected = list(range(start, start + count))
    test.assertEqual(covered, expected, "every index must be covered exactly once without gaps or overlaps")

    # Independent bottom-up interval resolution from leaves through joins to root.
    resolved = dict(leaves)
    for name, (jlo, ja, jb, left, right) in joins.items():
        test.assertIn(left, resolved)
        test.assertIn(right, resolved)
        llo, ln = resolved[left]
        rlo, rn = resolved[right]
        test.assertEqual((llo, ln), (jlo, ja))
        test.assertEqual((rlo, rn), (jlo + ja, jb), "joined subranges must be strictly adjacent")
        resolved[name] = (jlo, ja + jb)

    test.assertIn(root_name, resolved)
    test.assertEqual(resolved[root_name], (start, count), "root interval must equal input")
    test.assertIn("#print axioms result", source)


class TestGenerate(unittest.TestCase):
    def test_start7_count17_chunk4_tail_and_odd_leaves(self) -> None:
        src = leanmem.generate(7, 17, 4)
        leaves, _ = parse_tree(src)
        self.assertEqual(len(leaves), 5)  # odd number of leaves: 4+4+4+4+1
        self.assertIn((23, 1), leaves.values())  # 1-element tail
        verify_interval_tree(self, src, 7, 17, 4)

    def test_one_element_tail_cases(self) -> None:
        for start, count, chunk in [(0, 5, 2), (3, 10, 3), (12, 9, 4)]:
            with self.subTest(start=start, count=count, chunk=chunk):
                src = leanmem.generate(start, count, chunk)
                leaves, _ = parse_tree(src)
                self.assertEqual(min(n for _, n in leaves.values()), 1)
                verify_interval_tree(self, src, start, count, chunk)

    def test_odd_leaves_various(self) -> None:
        for start, count, chunk, exp_leaves in [(0, 9, 3, 3), (5, 21, 3, 7), (1, 15, 4, 4)]:
            with self.subTest(start=start, count=count, chunk=chunk):
                src = leanmem.generate(start, count, chunk)
                leaves, _ = parse_tree(src)
                self.assertEqual(len(leaves), exp_leaves)
                verify_interval_tree(self, src, start, count, chunk)

    def test_divisible_and_chunk_one(self) -> None:
        for start, count, chunk in [(0, 16, 4), (10, 12, 3), (2, 7, 1)]:
            with self.subTest(start=start, count=count, chunk=chunk):
                src = leanmem.generate(start, count, chunk)
                verify_interval_tree(self, src, start, count, chunk)

    def test_monolithic_baseline_and_consistent_result_type(self) -> None:
        for start, count, chunk in [(0, 1, 1), (7, 17, 17), (7, 17, 99)]:
            src = leanmem.generate(start, count, chunk)
            verify_interval_tree(self, src, start, count, chunk)
        whole = leanmem.generate(7, 17, 17)
        split = leanmem.generate(7, 17, 4)
        sig_re = re.compile(r"^theorem result : (check exampleAt \d+ \d+ = true)", re.MULTILINE)
        self.assertEqual(sig_re.search(whole).group(1), sig_re.search(split).group(1))

    def test_generate_rejects_invalid_args(self) -> None:
        for args in [(-1, 5, 2), (0, 0, 1), (0, -3, 1), (0, 5, 0), (0, 5, -2)]:
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    leanmem.generate(*args)

    def test_cli_generate_only_and_invalid_args_no_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            out_ok = root / "ok"
            cp = subprocess.run(
                [sys.executable, str(REPO_ROOT / "leanmem.py"), "--start", "7", "--count", "17", "--chunk", "4", "--generate-only", "--out", str(out_ok)],
                capture_output=True,
                text=True,
                cwd=str(REPO_ROOT),
            )
            self.assertEqual(cp.returncode, 0, cp.stderr)
            self.assertTrue((out_ok / "Whole.lean").is_file())
            self.assertTrue((out_ok / "Split.lean").is_file())

            # Non-empty directory must fail without modifying existing file.
            sentinel = out_ok / "Whole.lean"
            before = sentinel.read_bytes()
            cp_nonempty = subprocess.run(
                [sys.executable, str(REPO_ROOT / "leanmem.py"), "--start", "0", "--count", "4", "--chunk", "2", "--generate-only", "--out", str(out_ok)],
                capture_output=True,
                text=True,
                cwd=str(REPO_ROOT),
            )
            self.assertNotEqual(cp_nonempty.returncode, 0)
            self.assertEqual(sentinel.read_bytes(), before)

            # Invalid CLI parameter combinations must exit non-zero without altering pre-existing dir.
            invalid_cases = [
                ["--start", "-1", "--count", "10", "--chunk", "2"],
                ["--start", "0", "--count", "10", "--chunk", "0"],
                ["--start", "0", "--count", "10", "--chunk", "10"],
                ["--start", "0", "--count", "10", "--chunk", "12"],
                ["--start", "0", "--count", "10", "--chunk", "2", "--runs", "0"],
                ["--start", "0", "--count", "10", "--chunk", "2", "--timeout", "0"],
            ]
            for extra in invalid_cases:
                with self.subTest(extra=extra):
                    cp_bad = subprocess.run(
                        [sys.executable, str(REPO_ROOT / "leanmem.py"), *extra, "--generate-only", "--out", str(out_ok)],
                        capture_output=True,
                        text=True,
                        cwd=str(REPO_ROOT),
                    )
                    self.assertNotEqual(cp_bad.returncode, 0)
                    self.assertEqual(sentinel.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
