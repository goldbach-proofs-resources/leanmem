"""Tests for Lean command splitter and progressive prefix profiler (#10)."""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from leanmem_pkg import profile  # noqa: E402


SAMPLE_LEAN = """import Init

-- top-level comment mentioning def fake := 1
/- outer comment
   /- nested comment with theorem fake : True := trivial -/
   still inside comment
-/

namespace Outer.Inner

section Helpers

def msg : String := "def notACommand := \\"still string\\""

set_option Elab.async false in
private theorem light : True := trivial

/-- Docstring for heavy. -/
theorem heavy : 2 + 2 = 4 := rfl

end Helpers

end Outer.Inner
"""


class TestProfileSplitter(unittest.TestCase):
    def test_splits_commands_preserving_comments_strings_in_and_scopes(self) -> None:
        cmds = profile.split_lean_commands(SAMPLE_LEAN)
        names = [c.name for c in cmds]
        self.assertEqual(
            names,
            ["<imports>", "Outer.Inner", "Helpers", "msg", "light", "heavy", "Helpers", "Outer.Inner"],
        )
        # `set_option ... in` stays attached to `light`.
        light_cmd = cmds[4]
        self.assertIn("set_option Elab.async false in", light_cmd.text)
        self.assertIn("private theorem light", light_cmd.text)
        self.assertLessEqual(light_cmd.start_line, light_cmd.end_line)

        # `heavy` docstring stays attached and scopes close in LIFO order.
        heavy_cmd = cmds[5]
        self.assertIn("Docstring for heavy", heavy_cmd.text)
        prefix = profile.render_prefix(cmds, 5)
        self.assertTrue(prefix.rstrip().endswith("end Helpers\nend Inner\nend Outer"))

        # Full prefix has no extra closing `end`.
        full = profile.render_prefix(cmds, len(cmds) - 1)
        self.assertEqual(full.count("end Outer.Inner"), 1)

    def test_splits_repo_lean_files_cleanly(self) -> None:
        for rel in (
            "Range.lean",
            "RangeSpec.lean",
            "Witness.lean",
            "templates/IntervalTemplate.lean",
            "templates/ContinuationTemplate.lean",
        ):
            with self.subTest(rel=rel):
                src = (REPO_ROOT / rel).read_text(encoding="utf-8")
                cmds = profile.split_lean_commands(src)
                self.assertGreaterEqual(len(cmds), 3)
                self.assertEqual(cmds[-1].open_scopes_after, ())

    def test_mutual_block_stays_atomic_and_anonymous_section_closes(self) -> None:
        src = "import Init\nsection\nmutual\ndef a : Nat := 1\ndef b : Nat := 2\nend\nend\n"
        cmds = profile.split_lean_commands(src)
        self.assertEqual([c.kind for c in cmds], ["imports", "section", "mutual", "end"])
        prefix = profile.render_prefix(cmds, 2)
        self.assertTrue(prefix.rstrip().endswith("\n\nend"))

    def test_unsupported_syntax_raises_explicit_error(self) -> None:
        bad_cases = [
            "import Init\n/- unclosed comment\n",
            "import Init\n/- outer /- inner -/ still open\n",
            'import Init\ndef s := "unterminated\n',
            "import Init\nend\n",
            "import Init\nnamespace A\nend B\n",
            "import Init\nmutual\ndef a := 1\n",
            "import Init\n#exit\ndef a := 1\n",
            "import Init\ndef a := 1\nimport Range\n",
            "import Init\nset_option pp.all true in\n",
        ]
        for bad in bad_cases:
            with self.subTest(bad=bad):
                with self.assertRaises(profile.UnsupportedSyntaxError):
                    profile.split_lean_commands(bad)


class TestProfileRunner(unittest.TestCase):
    def test_progressive_non_monotonic_and_single_factor_flags(self) -> None:
        peaks = {0: 100.0, 1: 100.0, 2: 100.0, 3: 105.0, 4: 110.0, 5: 350.0, 6: 320.0, 7: 310.0}
        seen_flags = []
        seen_envs = []

        def fake_measure(k, src_file, log_file, extra_args, env):
            seen_flags.append(extra_args)
            seen_envs.append(env)
            if env.get("MIMALLOC_SHOW_STATS") == "1":
                log_file.write_text("heap stats:     peak\nreserved: 350 MiB\n", encoding="utf-8")
            else:
                log_file.write_text("", encoding="utf-8")
            return {"ok": True, "status": "ok", "peak_mib": peaks[k], "seconds": 0.1}

        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            src = root / "Sample.lean"
            src.write_text(SAMPLE_LEAN, encoding="utf-8")

            rep = profile.profile_prefixes(
                src,
                root / "out",
                disable_async=True,
                mimalloc_show_stats=True,
                mimalloc_purge_delay=0,
                measure_fn=fake_measure,
            )
            self.assertEqual(rep["heaviest_step"]["name"], "heavy")
            self.assertEqual(rep["heaviest_step"]["peak_delta_mib"], 240.0)
            # Non-monotonic drops (350 -> 320 -> 310) preserved!
            self.assertEqual(rep["non_monotonic_drops"], 2)
            self.assertEqual(rep["steps"][6]["peak_delta_mib"], -30.0)
            self.assertTrue(all("-DElab.async=false" in f for f in seen_flags))
            self.assertTrue(all(e.get("MIMALLOC_PURGE_DELAY") == "0" for e in seen_envs))
            self.assertTrue(rep["factors"]["mimalloc_stats_detected"])
            self.assertIn("NOT isolated true allocation", rep["caveat"])

    def test_binary_search_finds_first_over_threshold_or_failure(self) -> None:
        calls = []

        def fake_measure(k, src_file, log_file, extra_args, env):
            calls.append(k)
            if k >= 5:
                return {"ok": False, "status": "lean_mem_limit", "peak_mib": 400.0, "seconds": 0.2}
            return {"ok": True, "status": "ok", "peak_mib": 100.0 + k, "seconds": 0.1}

        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            src = root / "Sample.lean"
            src.write_text(SAMPLE_LEAN, encoding="utf-8")
            rep = profile.profile_prefixes(src, root / "bs", binary_search=True, measure_fn=fake_measure)
            self.assertEqual(rep["transition_index"], 5)
            self.assertEqual(rep["first_failure"]["name"], "heavy")
            self.assertLess(len(calls), 8)


if __name__ == "__main__":
    unittest.main()
