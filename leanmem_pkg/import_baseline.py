"""Empty-body import baseline measurements and rough-estimate diffs (#7)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import sys
from typing import Any, Callable, Mapping, Sequence

from . import runner, schema

_IMPORT_LINE_RE = re.compile(r"^\s*(?:prelude|import)\s+[A-Za-z_][A-Za-z0-9_.]*\s*$")
_MATHLIB_MISSING_RE = re.compile(
    r"(?:unknown module prefix 'Mathlib'|unknown package 'Mathlib'|object file.*Mathlib.*not found)",
    re.IGNORECASE,
)

ROUGH_DIFF_NOTE = (
    "Rough estimate only; peak difference may be negative due to allocator, "
    "shared-page, or sampling variance and must NOT be treated as exact private memory."
)


def extract_empty_import_body(source: str) -> str:
    """Keep only leading `prelude` and `import` lines (plus blank lines/comments)."""
    lines: list[str] = []
    for raw in source.replace("\r\n", "\n").splitlines():
        s = raw.strip()
        if not s or s.startswith("--"):
            lines.append(raw)
            continue
        if _IMPORT_LINE_RE.match(raw):
            lines.append(raw)
            continue
        break
    return "\n".join(lines).rstrip() + "\n"


def _opt_diff(a: float | int | None, b: float | int | None, digits: int | None = None) -> float | int | None:
    if a is None or b is None or isinstance(a, bool) or isinstance(b, bool):
        return None
    diff = a - b
    if digits is not None:
        return round(float(diff), digits)
    return diff


def compute_rough_diff(
    target: Mapping[str, Any] | None,
    baseline: Mapping[str, Any] | None,
    *,
    label: str,
) -> dict[str, Any]:
    """Compute target - baseline diff. Negative values are preserved and labeled rough."""
    if not target or not baseline or not target.get("ok") or not baseline.get("ok"):
        return {
            "label": label,
            "available": False,
            "is_rough_estimate": True,
            "peak_mib_delta": None,
            "seconds_delta": None,
            "ram_anon_bytes_delta": None,
            "ram_file_bytes_delta": None,
            "swap_peak_bytes_delta": None,
            "note": ROUGH_DIFF_NOTE,
            "unavailable_reason": "target_or_baseline_missing_or_failed",
        }
    t_mem = target.get("memory") or {}
    b_mem = baseline.get("memory") or {}
    return {
        "label": label,
        "available": True,
        "is_rough_estimate": True,
        "peak_mib_delta": _opt_diff(target.get("peak_mib"), baseline.get("peak_mib"), digits=2),
        "seconds_delta": _opt_diff(target.get("seconds"), baseline.get("seconds"), digits=3),
        "ram_anon_bytes_delta": _opt_diff(t_mem.get("ram_anon_bytes"), b_mem.get("ram_anon_bytes")),
        "ram_file_bytes_delta": _opt_diff(t_mem.get("ram_file_bytes"), b_mem.get("ram_file_bytes")),
        "swap_peak_bytes_delta": _opt_diff(t_mem.get("swap_peak_bytes"), b_mem.get("swap_peak_bytes")),
        "note": ROUGH_DIFF_NOTE,
    }


def _extract_entry(name: str, src_path: Path, raw: Mapping[str, Any]) -> dict[str, Any]:
    mem_raw = raw.get("memory") if isinstance(raw.get("memory"), Mapping) else {}
    mem = schema.empty_memory_record()
    mem.update(mem_raw)
    peak = raw.get("peak_mib")
    if isinstance(peak, bool) or not isinstance(peak, (int, float)) or float(peak) <= 0:
        peak = None
    else:
        peak = float(peak)
    mem["peak_mib"] = peak
    return {
        "fixture": name,
        "file": src_path.name,
        "ok": bool(raw.get("ok", False)),
        "status": str(raw.get("status", "ok" if raw.get("ok") else "unknown_termination")),
        "seconds": raw.get("seconds"),
        "peak_mib": peak,
        "memory": {
            "peak_rss_bytes": mem.get("peak_rss_bytes"),
            "peak_mib": peak,
            "ram_anon_bytes": mem.get("ram_anon_bytes"),
            "ram_file_bytes": mem.get("ram_file_bytes"),
            "swap_peak_bytes": mem.get("swap_peak_bytes"),
        },
        "skipped_reason": raw.get("skipped_reason"),
    }


def run_import_baseline(
    *,
    empty_path: Path,
    defs_path: Path | None,
    proof_path: Path | None,
    out_dir: Path,
    mathlib_path: Path | None = None,
    lean: str | None = None,
    timeout: float | None = None,
    max_memory_mib: int | None = None,
    extra_lean_args: Sequence[str] = (),
    disable_async: bool = True,
    measure_fn: Callable[[str, Path, Path], dict[str, Any]] | None = None,
    mathlib_available: bool | None = None,
) -> dict[str, Any]:
    """Measure empty-import, defs-only, proof, and optional Mathlib fixtures."""
    exe = lean or shutil.which("lean")
    if measure_fn is None and not exe:
        raise FileNotFoundError("Lean executable not found on PATH")

    out_dir.mkdir(parents=True, exist_ok=True)
    args = ["-j1", *extra_lean_args]
    if disable_async:
        args.append("-DElab.async=false")
    if max_memory_mib is not None:
        args.extend(["-M", str(max_memory_mib)])

    def _run_one(label: str, path: Path) -> dict[str, Any]:
        fdir = out_dir / label
        fdir.mkdir(parents=True, exist_ok=True)
        local_src = fdir / path.name
        local_src.write_text(path.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
        log = fdir / f"{label}.log"
        olean = fdir / f"{label}.olean"
        if measure_fn is not None:
            raw = measure_fn(label, local_src, log)
        else:
            assert exe is not None
            raw = runner.run_command_measured(
                [exe, *args, "-o", olean.name, local_src.name],
                cwd=fdir,
                log_path=log,
                out_dir=out_dir,
                timeout=timeout,
                phase="compile",
                artifact_paths={"source": local_src, "olean": olean},
            )
        return raw

    entries: dict[str, dict[str, Any]] = {}
    entries["empty"] = _extract_entry("empty", empty_path, _run_one("empty", empty_path))
    if defs_path is not None:
        entries["defs"] = _extract_entry("defs", defs_path, _run_one("defs", defs_path))
    if proof_path is not None:
        entries["proof"] = _extract_entry("proof", proof_path, _run_one("proof", proof_path))

    if mathlib_path is not None:
        if mathlib_available is False or not mathlib_path.is_file():
            entries["mathlib"] = {
                "fixture": "mathlib",
                "file": mathlib_path.name,
                "ok": False,
                "status": "skipped",
                "seconds": None,
                "peak_mib": None,
                "memory": {
                    "peak_rss_bytes": None,
                    "peak_mib": None,
                    "ram_anon_bytes": None,
                    "ram_file_bytes": None,
                    "swap_peak_bytes": None,
                },
                "skipped_reason": "mathlib_unavailable",
            }
        else:
            raw_m = _run_one("mathlib", mathlib_path)
            log_file = out_dir / "mathlib" / "mathlib.log"
            log_text = (
                log_file.read_text(encoding="utf-8", errors="replace")
                if log_file.is_file()
                else str(raw_m.get("log_text", ""))
            )
            if not raw_m.get("ok") and _MATHLIB_MISSING_RE.search(log_text):
                raw_m = {
                    "ok": False,
                    "status": "skipped",
                    "seconds": raw_m.get("seconds"),
                    "peak_mib": None,
                    "memory": schema.empty_memory_record(),
                    "skipped_reason": "mathlib_unavailable",
                }
            entries["mathlib"] = _extract_entry("mathlib", mathlib_path, raw_m)

    diffs = {
        "defs_minus_empty": compute_rough_diff(entries.get("defs"), entries.get("empty"), label="defs - empty"),
        "proof_minus_empty": compute_rough_diff(entries.get("proof"), entries.get("empty"), label="proof - empty"),
        "proof_minus_defs": compute_rough_diff(entries.get("proof"), entries.get("defs"), label="proof - defs"),
    }

    report = {
        "schema_version": schema.SCHEMA_VERSION,
        "platform": sys.platform,
        "threads": 1,
        "disable_async": disable_async,
        "cache_policy": "fresh_process_isolated_olean",
        "timeout_seconds": timeout,
        "max_memory_mib": max_memory_mib,
        "entries": entries,
        "diffs": diffs,
        "limitations": [
            ROUGH_DIFF_NOTE,
            "On non-Linux hosts or without a cgroup reader, anon/file/swap remain null (unavailable).",
        ],
    }
    schema.write_json_atomic(out_dir / "import_baseline.json", report)
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--empty", type=Path, required=True)
    parser.add_argument("--defs", type=Path, default=None)
    parser.add_argument("--proof", type=Path, default=None)
    parser.add_argument("--mathlib", type=Path, default=None)
    parser.add_argument("--skip-mathlib", action="store_true")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--lean", default=None)
    parser.add_argument("--timeout", type=float, default=None)
    parser.add_argument("--max-memory", type=int, default=None)
    parser.add_argument("--keep-async", action="store_true")
    args = parser.parse_args(argv)

    report = run_import_baseline(
        empty_path=args.empty,
        defs_path=args.defs,
        proof_path=args.proof,
        mathlib_path=args.mathlib,
        out_dir=args.out,
        lean=args.lean,
        timeout=args.timeout,
        max_memory_mib=args.max_memory,
        disable_async=not args.keep_async,
        mathlib_available=False if args.skip_mathlib else None,
    )
    print(json.dumps(report, indent=2))
    required_ok = all(
        report["entries"][k]["ok"] for k in ("empty", "defs", "proof") if k in report["entries"]
    )
    return 0 if required_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
