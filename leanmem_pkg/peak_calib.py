"""Cross-platform peak memory unit conversion, metadata, and calibration (#9)."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any, Callable, Sequence

KIB = 1024
MIB = 1024 * 1024

_WRAPPER_SUFFIXES = frozenset({".cmd", ".bat", ".sh", ".ps1", ".py"})


def ru_maxrss_to_bytes(raw_value: int | None, platform_name: str) -> int | None:
    """Convert POSIX getrusage/wait4 ru_maxrss to bytes.

    Linux (and BSD) report KiB; macOS (darwin) reports bytes.
    Returns None when raw_value is missing or non-positive (never fabricates 0).
    """
    plat = platform_name.lower()
    if plat in ("win32", "cygwin", "msys"):
        raise ValueError(f"ru_maxrss is not used on Windows platform {platform_name!r}")
    if raw_value is None or isinstance(raw_value, bool) or raw_value <= 0:
        return None
    if plat.startswith("darwin"):
        return int(raw_value)
    return int(raw_value) * KIB


def windows_working_set_to_bytes(raw_value: int | None) -> int | None:
    """Convert Windows PeakWorkingSetSize (already bytes) to bytes or None."""
    if raw_value is None or isinstance(raw_value, bool) or raw_value <= 0:
        return None
    return int(raw_value)


def raw_peak_to_bytes(raw_value: int | None, platform_name: str) -> int | None:
    """Dispatch platform peak conversion; never returns 0."""
    plat = platform_name.lower()
    if plat in ("win32", "cygwin", "msys"):
        return windows_working_set_to_bytes(raw_value)
    return ru_maxrss_to_bytes(raw_value, plat)


def bytes_to_mib(value: int | None, digits: int = 2) -> float | None:
    """Convert a positive byte count to MiB, or None if missing/non-positive."""
    if value is None or isinstance(value, bool) or value <= 0:
        return None
    return round(value / MIB, digits)


def detect_launcher(executable: str | None) -> dict[str, Any]:
    """Inspect an executable path for launcher/wrapper boundaries.

    Returns only basenames/labels (never host absolute directory paths).
    """
    if not executable:
        return {
            "executable_name": None,
            "resolved_name": None,
            "is_launcher": False,
            "launcher_kind": None,
            "accounting_boundary": "unknown executable",
        }

    p = Path(executable)
    exe_name = p.name
    exe_lower = exe_name.lower()
    parts_lower = [part.lower() for part in p.parts]
    resolved_name = exe_name
    is_symlink = False
    try:
        is_symlink = p.is_symlink()
        resolved_name = p.resolve().name
    except OSError:
        resolved_name = exe_name

    resolved_lower = resolved_name.lower()
    is_launcher = False
    kind: str | None = None

    if "elan" in exe_lower or "elan" in resolved_lower or ".elan" in parts_lower:
        if "toolchains" not in parts_lower or "elan" in exe_lower or "elan" in resolved_lower:
            is_launcher = True
            kind = "elan_proxy"
    elif "shims" in parts_lower:
        is_launcher = True
        kind = "shim"
    elif p.suffix.lower() in _WRAPPER_SUFFIXES:
        is_launcher = True
        kind = f"script_wrapper({p.suffix.lower()})"
    elif is_symlink and resolved_lower != exe_lower:
        kind = f"symlink_to({resolved_name})"

    if is_launcher:
        boundary = (
            "Executable looks like a launcher/wrapper; on Windows GetProcessMemoryInfo "
            "tracks only the direct child handle (not spawned grandchildren), and on POSIX "
            "wait4 tracks the direct child process (including after execv, excluding unwaited grandchildren). "
            "Invoke the toolchain binary directly when calibrating."
        )
    else:
        boundary = (
            "Direct executable; single-process peak only. Shared pages are included and "
            "concurrent workers or spawned grandchildren are not aggregated."
        )

    return {
        "executable_name": exe_name,
        "resolved_name": resolved_name,
        "is_symlink": is_symlink,
        "is_launcher": is_launcher,
        "launcher_kind": kind,
        "accounting_boundary": boundary,
    }


def measurement_metadata(
    platform_name: str,
    executable: str | None = None,
    poll_interval: float | None = None,
) -> dict[str, Any]:
    """Return structured metadata describing how peak memory is measured."""
    plat = platform_name.lower()
    if plat in ("win32", "cygwin", "msys"):
        method = "GetProcessMemoryInfo.PeakWorkingSetSize"
        raw_unit = "bytes"
        metric_kind = "working_set_peak"
        covers_grandchildren = False
        errors = [
            "polling_interval_may_miss_transient_spike",
            "fast_exit_before_query_may_yield_none",
            "includes_shared_pages",
            "excludes_paged_out_swap_and_commit_charge",
            "excludes_child_or_wrapper_grandchildren",
        ]
    elif plat.startswith("darwin"):
        method = "wait4.ru_maxrss"
        raw_unit = "bytes"
        metric_kind = "rss_hwm"
        covers_grandchildren = False
        errors = [
            "includes_shared_pages",
            "excludes_compressed_or_swapped_pages",
            "does_not_aggregate_concurrent_workers",
        ]
    else:
        method = "wait4.ru_maxrss"
        raw_unit = "kib"
        metric_kind = "rss_hwm"
        covers_grandchildren = False
        errors = [
            "includes_shared_pages_and_file_backed_mappings",
            "excludes_swap_and_zram",
            "does_not_aggregate_concurrent_workers",
            "kernel_rss_counter_may_lag_slightly_on_fast_alloc",
        ]

    meta: dict[str, Any] = {
        "platform": plat,
        "method": method,
        "raw_unit": raw_unit,
        "metric_kind": metric_kind,
        "includes_shared_pages": True,
        "covers_swap": False,
        "covers_grandchildren": covers_grandchildren,
        "known_error_sources": errors,
        "launcher": detect_launcher(executable),
    }
    if poll_interval is not None:
        meta["poll_interval_seconds"] = poll_interval
    return meta


def query_windows_working_set_bytes(handle: int) -> int | None:
    """Query PeakWorkingSetSize in bytes for an open Windows process handle."""
    if os.name != "nt":
        raise RuntimeError("Windows process memory query is only supported on Windows")
    import ctypes as c
    from ctypes import wintypes

    class _ProcessMemoryCounters(c.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", c.c_size_t),
            ("WorkingSetSize", c.c_size_t),
            ("QuotaPeakPagedPoolUsage", c.c_size_t),
            ("QuotaPagedPoolUsage", c.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", c.c_size_t),
            ("QuotaNonPagedPoolUsage", c.c_size_t),
            ("PagefileUsage", c.c_size_t),
            ("PeakPagefileUsage", c.c_size_t),
        ]

    psapi = c.WinDLL("psapi", use_last_error=True)
    fn = psapi.GetProcessMemoryInfo
    fn.argtypes = [wintypes.HANDLE, c.POINTER(_ProcessMemoryCounters), wintypes.DWORD]
    fn.restype = wintypes.BOOL

    counters = _ProcessMemoryCounters()
    counters.cb = c.sizeof(counters)
    ok = fn(wintypes.HANDLE(int(handle)), c.byref(counters), counters.cb)
    if not ok:
        return None
    return windows_working_set_to_bytes(int(counters.PeakWorkingSetSize))


def sample_windows_peak(
    proc: Any,
    query_fn: Callable[[Any], int | None] | None = None,
    *,
    poll_interval: float = 0.005,
    deadline: float | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
) -> tuple[int | None, dict[str, Any]]:
    """Poll a Windows process handle for PeakWorkingSetSize until exit or deadline.

    Also performs one final query after exit while the process handle remains
    open so very fast children can still be measured. Never returns 0; returns
    None on query failure or missing positive samples.
    """
    if query_fn is None:
        query_fn = query_windows_working_set_bytes

    peak: int | None = None
    attempted = 0
    succeeded = 0
    failed = 0
    poll_iterations = 0
    timed_out = False
    last_error: str | None = None
    handle = getattr(proc, "_handle", None)

    def _probe() -> None:
        nonlocal peak, attempted, succeeded, failed, last_error
        attempted += 1
        try:
            raw = query_fn(handle)
        except OSError as exc:
            failed += 1
            last_error = str(exc)
            return
        val = windows_working_set_to_bytes(raw)
        if val is None:
            failed += 1
            last_error = "query_returned_none_or_zero"
        else:
            succeeded += 1
            if peak is None or val > peak:
                peak = val

    while proc.poll() is None:
        poll_iterations += 1
        _probe()
        if deadline is not None:
            remaining = deadline - monotonic_fn()
            if remaining <= 0:
                timed_out = True
                break
            sleep_fn(min(poll_interval, remaining))
        else:
            sleep_fn(poll_interval)

    if not timed_out and handle is not None:
        _probe()

    fast_exit = poll_iterations == 0
    missing_reason: str | None = None
    if peak is None:
        if fast_exit and failed > 0:
            missing_reason = "fast_exit_and_query_failed"
        elif failed > 0:
            missing_reason = f"query_failed:{last_error or 'unknown'}"
        elif fast_exit:
            missing_reason = "fast_exit_no_sample"
        else:
            missing_reason = "no_positive_sample"

    info = {
        "poll_iterations": poll_iterations,
        "samples_attempted": attempted,
        "samples_succeeded": succeeded,
        "samples_failed": failed,
        "fast_exit": fast_exit,
        "timed_out": timed_out,
        "last_error": last_error,
        "missing_reason": missing_reason,
    }
    return peak, info


def run_allocator_child(mb: int, touch: bool = True, hold_ms: int = 100) -> int:
    """Allocate `mb` MiB, optionally touch every 4 KiB page, and hold briefly."""
    if mb < 0:
        raise ValueError("mb must be >= 0")
    buf = bytearray(mb * MIB)
    if touch and mb > 0:
        page = 4096
        for offset in range(0, len(buf), page):
            buf[offset] = 1
        buf[-1] = 1
    if hold_ms > 0:
        time.sleep(hold_ms / 1000.0)
    # Keep buffer referenced until sleep finishes.
    return 0 if (len(buf) == mb * MIB) else 2


def measure_child_peak(
    cmd: Sequence[str],
    *,
    poll_interval: float = 0.005,
    timeout: float | None = 30.0,
    cwd: Path | None = None,
) -> dict[str, Any]:
    """Measure a direct child process peak without importing runner."""
    started = time.perf_counter()
    meta = measurement_metadata(sys.platform, executable=cmd[0] if cmd else None, poll_interval=poll_interval if os.name == "nt" else None)
    peak_bytes: int | None = None
    missing_reason: str | None = None
    detail: dict[str, Any] = {}
    with subprocess.Popen(
        list(cmd),
        cwd=str(cwd) if cwd is not None else None,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ) as proc:
        if os.name == "nt":
            deadline = (time.monotonic() + timeout) if timeout is not None else None
            peak_bytes, detail = sample_windows_peak(proc, poll_interval=poll_interval, deadline=deadline)
            if detail.get("timed_out"):
                proc.kill()
                proc.wait()
            missing_reason = detail.get("missing_reason")
            rc = proc.returncode
        else:
            _, status, usage = os.wait4(proc.pid, 0)
            rc = os.waitstatus_to_exitcode(status)
            proc.returncode = rc
            raw = getattr(usage, "ru_maxrss", None)
            peak_bytes = ru_maxrss_to_bytes(raw, sys.platform)
            detail = {"raw_ru_maxrss": raw}
            if peak_bytes is None:
                missing_reason = "ru_maxrss_non_positive"
    seconds = round(time.perf_counter() - started, 3)
    return {
        "returncode": rc,
        "seconds": seconds,
        "peak_bytes": peak_bytes,
        "peak_mib": bytes_to_mib(peak_bytes),
        "missing_reason": missing_reason,
        "detail": detail,
        "measurement": meta,
    }


def self_check(
    sizes_mb: Sequence[int] = (8, 32),
    *,
    hold_ms: int = 80,
    touch: bool = True,
    python_exe: str | None = None,
) -> dict[str, Any]:
    """Run controlled allocator children and return calibration readings."""
    exe = python_exe or sys.executable
    repo_root = Path(__file__).resolve().parent.parent
    results: list[dict[str, Any]] = []
    for mb in sizes_mb:
        cmd = [exe, "-m", "leanmem_pkg.peak_calib", "_alloc", "--mb", str(mb), "--hold-ms", str(hold_ms)]
        if not touch:
            cmd.append("--no-touch")
        res = measure_child_peak(cmd, cwd=repo_root)
        results.append(
            {
                "requested_mb": mb,
                "touched": touch,
                "hold_ms": hold_ms,
                **res,
            }
        )
    return {
        "platform": sys.platform,
        "results": results,
        "note": (
            "Measured peak includes the Python interpreter baseline and shared pages. "
            "Missing or failed queries report null (never 0)."
        ),
    }


def comparison_commands() -> dict[str, list[str]]:
    """Return reproducible calibration commands for Linux, macOS, and Windows."""
    return {
        "linux": [
            "python3 -m leanmem_pkg.peak_calib check --sizes 0 16 64 --hold-ms 150",
            "python3 -m leanmem_pkg.peak_calib check --sizes 64 --hold-ms 0 --no-touch",
        ],
        "macos": [
            "python3 -m leanmem_pkg.peak_calib check --sizes 0 16 64 --hold-ms 150",
        ],
        "windows": [
            "python -m leanmem_pkg.peak_calib check --sizes 0 16 64 --hold-ms 150",
            "python -m leanmem_pkg.peak_calib check --sizes 64 --hold-ms 0",
        ],
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="subcmd", required=True)

    p_check = sub.add_parser("check", help="Run allocator child calibration self-check")
    p_check.add_argument("--sizes", type=int, nargs="+", default=[8, 32])
    p_check.add_argument("--hold-ms", type=int, default=80)
    p_check.add_argument("--no-touch", action="store_true")

    p_alloc = sub.add_parser("_alloc", help="Internal allocator helper child")
    p_alloc.add_argument("--mb", type=int, required=True)
    p_alloc.add_argument("--hold-ms", type=int, default=100)
    p_alloc.add_argument("--no-touch", action="store_true")

    sub.add_parser("commands", help="Print cross-platform comparison commands")

    args = parser.parse_args(argv)
    if args.subcmd == "_alloc":
        return run_allocator_child(args.mb, touch=not args.no_touch, hold_ms=args.hold_ms)
    if args.subcmd == "commands":
        print(json.dumps(comparison_commands(), indent=2))
        return 0
    report = self_check(args.sizes, hold_ms=args.hold_ms, touch=not args.no_touch)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
