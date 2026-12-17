"""Tests for cross-platform peak unit conversion, fast exit, and query failure (#9)."""

from __future__ import annotations

import pathlib
import sys
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from leanmem_pkg import peak_calib  # noqa: E402


class _FakeProc:
    def __init__(self, polls, handle=1234):
        self._polls = list(polls)
        self._handle = handle

    def poll(self):
        if self._polls:
            return self._polls.pop(0)
        return 0


class TestPeakCalib(unittest.TestCase):
    def test_unit_conversions(self) -> None:
        # Linux reports KiB
        self.assertEqual(peak_calib.ru_maxrss_to_bytes(2048, "linux"), 2048 * 1024)
        self.assertEqual(peak_calib.bytes_to_mib(peak_calib.ru_maxrss_to_bytes(10240, "linux")), 10.0)
        # macOS reports bytes
        self.assertEqual(peak_calib.ru_maxrss_to_bytes(10 * 1024 * 1024, "darwin"), 10 * 1024 * 1024)
        # Windows working set reports bytes
        self.assertEqual(peak_calib.windows_working_set_to_bytes(4 * 1024 * 1024), 4 * 1024 * 1024)
        self.assertEqual(peak_calib.raw_peak_to_bytes(8192, "win32"), 8192)
        with self.assertRaises(ValueError):
            peak_calib.ru_maxrss_to_bytes(100, "win32")

    def test_missing_or_zero_returns_none_never_zero(self) -> None:
        for bad in (None, 0, -5, False):
            self.assertIsNone(peak_calib.ru_maxrss_to_bytes(bad, "linux"))
            self.assertIsNone(peak_calib.ru_maxrss_to_bytes(bad, "darwin"))
            self.assertIsNone(peak_calib.windows_working_set_to_bytes(bad))
            self.assertIsNone(peak_calib.bytes_to_mib(bad))

    def test_windows_fast_exit_and_query_failure(self) -> None:
        # Fast exit: already exited before first loop poll, but post-exit query succeeds while handle is open.
        proc = _FakeProc([0])
        peak, info = peak_calib.sample_windows_peak(proc, query_fn=lambda _h: 5 * 1024 * 1024, sleep_fn=lambda _: None)
        self.assertEqual(peak, 5 * 1024 * 1024)
        self.assertTrue(info["fast_exit"])
        self.assertEqual(info["samples_succeeded"], 1)

        # Query failure (returns None or raises OSError) -> None, NEVER 0.
        proc_fail = _FakeProc([None, None, 0])
        peak2, info2 = peak_calib.sample_windows_peak(proc_fail, query_fn=lambda _h: None, sleep_fn=lambda _: None)
        self.assertIsNone(peak2)
        self.assertIsNotNone(info2["missing_reason"])

        def boom(_h):
            raise OSError("access denied")

        proc_err = _FakeProc([None, 0])
        peak3, info3 = peak_calib.sample_windows_peak(proc_err, query_fn=boom, sleep_fn=lambda _: None)
        self.assertIsNone(peak3)
        self.assertIn("access denied", info3["missing_reason"])

        # Tracks maximum across polls.
        vals = iter([100, 500, 300, 400])
        proc_max = _FakeProc([None, None, None, 0])
        peak4, _ = peak_calib.sample_windows_peak(proc_max, query_fn=lambda _h: next(vals), sleep_fn=lambda _: None)
        self.assertEqual(peak4, 500)

    def test_launcher_metadata_has_no_host_paths(self) -> None:
        info = peak_calib.detect_launcher("/home/alice/.elan/bin/lean")
        self.assertTrue(info["is_launcher"])
        self.assertEqual(info["launcher_kind"], "elan_proxy")
        self.assertEqual(info["executable_name"], "lean")
        self.assertNotIn("/home/alice", str(info))

        info_win = peak_calib.detect_launcher(r"C:\Users\bob\bin\wrapper.cmd")
        self.assertTrue(info_win["is_launcher"])
        self.assertNotIn("C:\\Users", str(info_win))

        direct = peak_calib.detect_launcher("lean")
        self.assertFalse(direct["is_launcher"])

    def test_allocator_self_check_runs(self) -> None:
        rep = peak_calib.self_check(sizes_mb=(0, 8), hold_ms=30, touch=True)
        self.assertEqual(len(rep["results"]), 2)
        for item in rep["results"]:
            self.assertEqual(item["returncode"], 0)
            if item["peak_mib"] is not None:
                self.assertGreater(item["peak_mib"], 0.0)


if __name__ == "__main__":
    unittest.main()
