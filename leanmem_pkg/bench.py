"""Reproducible benchmark runner and paired-statistics summary CLI (#6)."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import shutil
import statistics
import sys
from typing import Any, Callable, Mapping, Sequence

from . import audit, runner, schema


def _percentile(sorted_vals: Sequence[float], p: float) -> float:
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = (len(sorted_vals) - 1) * p
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac)


def _dist_stats(values: Sequence[float], digits: int = 3) -> dict[str, Any]:
    if not values:
        return {
            "n": 0,
            "median": None,
            "q1": None,
            "q3": None,
            "iqr": None,
            "stdev": None,
            "min": None,
            "max": None,
        }
    sv = sorted(float(v) for v in values)
    q1 = _percentile(sv, 0.25)
    q3 = _percentile(sv, 0.75)
    return {
        "n": len(sv),
        "median": round(statistics.median(sv), digits),
        "q1": round(q1, digits),
        "q3": round(q3, digits),
        "iqr": round(q3 - q1, digits),
        "stdev": round(statistics.stdev(sv), digits) if len(sv) >= 2 else None,
        "min": round(sv[0], digits),
        "max": round(sv[-1], digits),
    }


def _valid_pos(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    f = float(val)
    return f if f > 0.0 else None


def _valid_num(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    return float(val)


def summarize_paired(
    report: Mapping[str, Any],
    *,
    baseline_variant: str = "Whole",
    candidate_variant: str = "Split",
    warmup_runs: int | None = None,
    min_runs: int = 5,
) -> dict[str, Any]:
    """Compute paired peak/time deltas, dispersion, and separate unpaired failures."""
    norm = schema.normalize_legacy_report(report)
    raw_warmup = warmup_runs if warmup_runs is not None else int((report.get("warmup_runs") or 0))
    if raw_warmup < 0:
        raise ValueError("warmup_runs must be >= 0")

    grouped: dict[tuple[str, int], dict[str, Mapping[str, Any]]] = {}
    warmup_discarded = 0
    for sample in norm["samples"]:
        run_no = sample.get("run")
        if not isinstance(run_no, int):
            continue
        if run_no <= raw_warmup or bool(sample.get("warmup", False)):
            warmup_discarded += 1
            continue
        case_id = str(sample.get("case_id", "default"))
        variant = str(sample.get("variant", ""))
        if variant not in (baseline_variant, candidate_variant):
            continue
        grouped.setdefault((case_id, run_no), {})[variant] = sample

    paired_rows: list[dict[str, Any]] = []
    unpaired_failures: list[dict[str, Any]] = []
    failure_counts: dict[str, Any] = {
        "baseline": 0,
        "candidate": 0,
        "total": 0,
        "by_reason": {},
    }

    def _record_fail(side: str, rec: Mapping[str, Any]) -> None:
        failure_counts[side] += 1
        failure_counts["total"] += 1
        reason = str(rec.get("status") or "unknown_termination")
        failure_counts["by_reason"][reason] = failure_counts["by_reason"].get(reason, 0) + 1

    for (case_id, run_no) in sorted(grouped):
        pair = grouped[(case_id, run_no)]
        base = pair.get(baseline_variant)
        cand = pair.get(candidate_variant)

        base_ok = bool(base and base.get("ok", True))
        cand_ok = bool(cand and cand.get("ok", True))
        if base is not None and not base_ok:
            _record_fail("baseline", base)
        if cand is not None and not cand_ok:
            _record_fail("candidate", cand)

        if base is None or cand is None:
            unpaired_failures.append(
                {
                    "case_id": case_id,
                    "run": run_no,
                    "reason": "missing_counterpart",
                    "baseline_present": base is not None,
                    "candidate_present": cand is not None,
                    "baseline_status": base.get("status") if base else None,
                    "candidate_status": cand.get("status") if cand else None,
                }
            )
            continue

        if not (base_ok and cand_ok):
            reason = "both_failed" if (not base_ok and not cand_ok) else "one_sided_failure"
            unpaired_failures.append(
                {
                    "case_id": case_id,
                    "run": run_no,
                    "reason": reason,
                    "baseline_ok": base_ok,
                    "candidate_ok": cand_ok,
                    "baseline_status": base.get("status"),
                    "candidate_status": cand.get("status"),
                    "baseline_peak_mib": _valid_pos(base.get("peak_mib")),
                    "candidate_peak_mib": _valid_pos(cand.get("peak_mib")),
                }
            )
            continue

        b_peak = _valid_pos(base.get("peak_mib"))
        c_peak = _valid_pos(cand.get("peak_mib"))
        b_sec = _valid_num(base.get("seconds"))
        c_sec = _valid_num(cand.get("seconds"))
        if b_peak is None or c_peak is None or b_sec is None or c_sec is None:
            unpaired_failures.append(
                {
                    "case_id": case_id,
                    "run": run_no,
                    "reason": "missing_metric",
                    "baseline_peak_mib": b_peak,
                    "candidate_peak_mib": c_peak,
                    "baseline_seconds": b_sec,
                    "candidate_seconds": c_sec,
                }
            )
            continue

        peak_delta = round(c_peak - b_peak, 3)
        peak_pct = round((peak_delta / b_peak) * 100.0, 2)
        time_delta = round(c_sec - b_sec, 4)
        time_pct = round((time_delta / b_sec) * 100.0, 2) if b_sec > 0 else None
        paired_rows.append(
            {
                "case_id": case_id,
                "run": run_no,
                "baseline_peak_mib": b_peak,
                "candidate_peak_mib": c_peak,
                "peak_delta_mib": peak_delta,
                "peak_delta_pct": peak_pct,
                "baseline_seconds": b_sec,
                "candidate_seconds": c_sec,
                "time_delta_seconds": time_delta,
                "time_delta_pct": time_pct,
            }
        )

    peak_deltas = [r["peak_delta_mib"] for r in paired_rows]
    time_deltas = [r["time_delta_seconds"] for r in paired_rows]
    peak_delta_stats = _dist_stats(peak_deltas, digits=3)
    time_delta_stats = _dist_stats(time_deltas, digits=4)

    warnings: list[str] = []
    meets_min = len(paired_rows) >= min_runs
    if not meets_min:
        warnings.append(
            f"only {len(paired_rows)} paired passing run(s); recommended minimum is {min_runs}"
        )
    if unpaired_failures:
        warnings.append(
            f"{len(unpaired_failures)} run(s) excluded from paired deltas and listed under unpaired_failures"
        )

    med_delta = peak_delta_stats["median"]
    peak_regression = bool(med_delta is not None and med_delta > 0.0)
    med_time_delta = time_delta_stats["median"]
    time_regression = bool(med_time_delta is not None and med_time_delta > 0.0)

    return {
        "schema_version": schema.SCHEMA_VERSION,
        "baseline_variant": baseline_variant,
        "candidate_variant": candidate_variant,
        "warmup": {
            "warmup_runs": raw_warmup,
            "discarded_samples": warmup_discarded,
            "handling": "excluded_from_paired_stats" if raw_warmup > 0 else "none",
        },
        "paired_count": len(paired_rows),
        "unpaired_count": len(unpaired_failures),
        "min_runs_required": min_runs,
        "meets_min_paired_runs": meets_min,
        "failure_counts": failure_counts,
        "baseline_peak_mib": _dist_stats([r["baseline_peak_mib"] for r in paired_rows], digits=3),
        "candidate_peak_mib": _dist_stats([r["candidate_peak_mib"] for r in paired_rows], digits=3),
        "paired_peak_delta_mib": peak_delta_stats,
        "baseline_seconds": _dist_stats([r["baseline_seconds"] for r in paired_rows], digits=4),
        "candidate_seconds": _dist_stats([r["candidate_seconds"] for r in paired_rows], digits=4),
        "paired_time_delta_seconds": time_delta_stats,
        "peak_regression_detected": peak_regression,
        "time_regression_detected": time_regression,
        "paired": paired_rows,
        "unpaired_failures": unpaired_failures,
        "warnings": warnings,
        "caveat": (
            "Synthetic benchmark summary only; do not extrapolate peak or latency deltas "
            "to production proofs."
        ),
    }


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def run_manifest(
    manifest_path: Path,
    out_dir: Path,
    *,
    lean: str | None = None,
    runs: int | None = None,
    warmup: int | None = None,
    timeout: float | None = None,
    measure_fn: Callable[[str, str, int, Path, Path], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute a benchmark manifest with alternating order and isolated artifacts."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    total_measured = runs if runs is not None else int(manifest.get("min_runs", 5))
    warmup_runs = warmup if warmup is not None else int(manifest.get("warmup_runs", 1))
    if total_measured < 1 or warmup_runs < 0:
        raise ValueError("runs must be >= 1 and warmup >= 0")

    exe = lean or shutil.which("lean")
    if measure_fn is None and not exe:
        raise FileNotFoundError("Lean executable not found on PATH")

    root = _repo_root()
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    import leanmem as lm  # local top-level generator

    out_dir.mkdir(parents=True, exist_ok=True)
    samples: list[dict[str, Any]] = []
    total_runs = warmup_runs + total_measured

    for case in manifest.get("cases", []):
        case_id = str(case["id"])
        kind = str(case["kind"])
        case_dir = out_dir / case_id
        case_dir.mkdir(parents=True, exist_ok=True)

        variant_sources: dict[str, str] = {}
        if kind == "compute_range":
            start = int(case.get("start", 0))
            count = int(case["count"])
            chunk = int(case["chunk"])
            variant_sources["Whole"] = lm.generate(start, count, count)
            variant_sources["Split"] = lm.generate(start, count, chunk)
        elif kind in ("import_only", "file"):
            src_path = (root / case["file"]).resolve()
            text = src_path.read_text(encoding="utf-8")
            variant_sources["Whole"] = text
            variant_sources["Split"] = text
        elif kind == "multi_decl":
            decl_count = int(case.get("decl_count", 16))
            lines = ["import Init", "namespace MultiDeclBench"]
            for i in range(decl_count):
                lines.append(f"theorem t_{i} : {i} + 1 = {i + 1} := rfl")
            lines.append("end MultiDeclBench")
            text = "\n".join(lines) + "\n"
            variant_sources["Whole"] = text
            variant_sources["Split"] = text
        elif kind == "pair_files":
            variant_sources["Whole"] = (root / case["baseline_file"]).read_text(encoding="utf-8")
            variant_sources["Split"] = (root / case["candidate_file"]).read_text(encoding="utf-8")
        else:
            raise ValueError(f"unsupported benchmark case kind: {kind!r}")

        for run_idx in range(1, total_runs + 1):
            order = ["Whole", "Split"] if run_idx % 2 == 1 else ["Split", "Whole"]
            for variant in order:
                rdir = case_dir / f"r{run_idx:02d}_{variant}"
                rdir.mkdir(parents=True, exist_ok=True)
                sfile = rdir / f"{variant}.lean"
                lfile = rdir / f"{variant}.log"
                ofile = rdir / f"{variant}.olean"
                sfile.write_text(variant_sources[variant], encoding="utf-8", newline="\n")
                if measure_fn is not None:
                    res = dict(measure_fn(case_id, variant, run_idx, sfile, lfile))
                else:
                    assert exe is not None
                    res = runner.run_command_measured(
                        [exe, "-j1", "-DElab.async=false", "-o", ofile.name, sfile.name],
                        cwd=rdir,
                        log_path=lfile,
                        out_dir=out_dir,
                        timeout=timeout,
                        phase="compile",
                        artifact_paths={"source": sfile, "olean": ofile},
                        audit_fn=lambda _txt, src=variant_sources[variant]: audit.check_source_guards(src),
                    )
                row = {
                    "case_id": case_id,
                    "category": case.get("category", kind),
                    "run": run_idx,
                    "warmup": run_idx <= warmup_runs,
                    "variant": variant,
                    **res,
                }
                samples.append(row)
                raw_report = {
                    "schema_version": schema.SCHEMA_VERSION,
                    "manifest": manifest_path.name,
                    "tier": manifest.get("tier"),
                    "toolchain": manifest.get("toolchain"),
                    "threads": 1,
                    "cache_policy": manifest.get("cache_policy", "fresh_process_isolated_olean"),
                    "warmup_runs": warmup_runs,
                    "runs": total_runs,
                    "platform": sys.platform,
                    "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                    "samples": samples,
                }
                schema.write_json_atomic(out_dir / "report.json", raw_report)

    summary_all = summarize_paired(
        {"schema_version": schema.SCHEMA_VERSION, "samples": samples, "warmup_runs": warmup_runs},
        warmup_runs=warmup_runs,
        min_runs=int(manifest.get("min_runs", 5)),
    )
    by_case: dict[str, Any] = {}
    for case in manifest.get("cases", []):
        cid = str(case["id"])
        csamples = [s for s in samples if s["case_id"] == cid]
        by_case[cid] = summarize_paired(
            {"schema_version": schema.SCHEMA_VERSION, "samples": csamples, "warmup_runs": warmup_runs},
            warmup_runs=warmup_runs,
            min_runs=int(manifest.get("min_runs", 5)),
        )
    final = {
        "schema_version": schema.SCHEMA_VERSION,
        "manifest": manifest_path.name,
        "tier": manifest.get("tier"),
        "overall": summary_all,
        "by_case": by_case,
    }
    schema.write_json_atomic(out_dir / "paired_summary.json", final)
    return final


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="subcmd", required=True)

    p_sum = sub.add_parser("summarize", help="Compute paired statistics from a report JSON")
    p_sum.add_argument("report", type=Path)
    p_sum.add_argument("--baseline", default="Whole")
    p_sum.add_argument("--candidate", default="Split")
    p_sum.add_argument("--warmup", type=int, default=None)
    p_sum.add_argument("--min-runs", type=int, default=5)
    p_sum.add_argument("--out", type=Path, default=None)

    p_run = sub.add_parser("run", help="Execute a benchmark manifest")
    p_run.add_argument("manifest", type=Path)
    p_run.add_argument("--out", type=Path, required=True)
    p_run.add_argument("--lean", default=None)
    p_run.add_argument("--runs", type=int, default=None)
    p_run.add_argument("--warmup", type=int, default=None)
    p_run.add_argument("--timeout", type=float, default=None)

    args = parser.parse_args(argv)
    if args.subcmd == "summarize":
        raw = json.loads(args.report.read_text(encoding="utf-8"))
        summary = summarize_paired(
            raw,
            baseline_variant=args.baseline,
            candidate_variant=args.candidate,
            warmup_runs=args.warmup,
            min_runs=args.min_runs,
        )
        if args.out is not None:
            schema.write_json_atomic(args.out, summary)
        print(json.dumps(summary, indent=2))
        return 0

    result = run_manifest(
        args.manifest,
        args.out,
        lean=args.lean,
        runs=args.runs,
        warmup=args.warmup,
        timeout=args.timeout,
    )
    print(json.dumps(result, indent=2))
    return 0 if result["overall"]["failure_counts"]["total"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
