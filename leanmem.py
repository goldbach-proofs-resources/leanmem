"""Generate and measure equivalent monolithic and chunked Lean checks."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any, Mapping, Sequence

from leanmem_pkg import audit, peak_calib, runner, schema


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _read_toolchain() -> str | None:
    tc = Path(__file__).with_name("lean-toolchain")
    if tc.is_file():
        return tc.read_text(encoding="utf-8").strip()
    return None


def generate(start: int, count: int, chunk: int) -> str:
    if start < 0 or count < 1 or chunk < 1:
        raise ValueError("expected start >= 0, count >= 1 and chunk >= 1")
    prelude = Path(__file__).with_name("Range.lean").read_text(encoding="utf-8")
    lines = [prelude, "namespace LeanMem", "set_option Elab.async false", ""]
    target = f"theorem result : check exampleAt {start} {count} = true := by"
    if chunk >= count:
        lines += [target, "  decide +kernel"]
    else:
        # Form a balanced tree so each join refers to two adjacent ranges.
        level = []
        for lo in range(start, start + count, chunk):
            n = min(chunk, start + count - lo)
            name = f"part_{lo}_{n}"
            lines += [f"private theorem {name} : check exampleAt {lo} {n} = true := by",
                      "  decide +kernel"]
            level.append((lo, n, name))
        while len(level) > 1:
            merged = []
            for i in range(0, len(level) - 1, 2):
                lo, a, left = level[i]
                _, b, right = level[i + 1]
                name = f"part_{lo}_{a + b}"
                lines += [f"private theorem {name} : check exampleAt {lo} {a+b} = true :=",
                          f"  join exampleAt {lo} {a} {b} {left} {right}"]
                merged.append((lo, a + b, name))
            if len(level) % 2:
                merged.append(level[-1])
            level = merged
        lines += [target, f"  exact {level[0][2]}"]
    return "\n".join(lines + ["#print axioms result", "end LeanMem", ""])


def windows_peak(proc: Any, *, poll_interval: float = 0.005, deadline: float | None = None) -> int | None:
    """Return PeakWorkingSetSize in bytes for a Windows process, or None on failure."""
    peak, _ = peak_calib.sample_windows_peak(proc, poll_interval=poll_interval, deadline=deadline)
    return peak


def measure(
    lean: str,
    path: Path,
    *,
    timeout: float | None = None,
    log_path: Path | None = None,
    olean_path: Path | None = None,
    out_dir: Path | None = None,
    phase: str = "compile",
    extra_args: Sequence[str] = (),
    env: Mapping[str, str] | None = None,
    source_text: str | None = None,
    expected_start: int | None = None,
    expected_count: int | None = None,
    expected_prelude: str | None = None,
    policy: str = "goldbach-ci",
    strict_audit: bool = False,
    baseline_axioms: Sequence[str] | None = None,
    concurrency: int = 1,
    raise_on_failure: bool = False,
) -> dict[str, Any]:
    """Compile a single Lean file in a fresh `-j1` process with isolated artifacts."""
    log = log_path or path.with_suffix(".log")
    olean = olean_path or path.with_suffix(".olean")
    cmd = [lean, "-j1", *extra_args, "-o", olean.name, path.name]

    def _audit_fn(log_text: str) -> dict[str, Any]:
        if source_text is not None:
            return audit.audit_source(
                source_text,
                log_text=log_text,
                expected_start=expected_start,
                expected_count=expected_count,
                expected_prelude=expected_prelude,
                policy=policy,
                strict=strict_audit,
                baseline_axioms=baseline_axioms,
                require_axiom_report=True,
            )
        return audit.check_axioms(
            log_text,
            target_name="LeanMem.result",
            policy=policy,
            strict=strict_audit,
            baseline_axioms=baseline_axioms,
        )

    attempt = runner.run_command_measured(
        cmd,
        cwd=path.parent,
        log_path=log,
        out_dir=out_dir or path.parent,
        timeout=timeout,
        env=env,
        phase=phase,
        concurrency=concurrency,
        artifact_paths={"source": path, "olean": olean},
        audit_fn=_audit_fn if (source_text is not None or expected_start is not None) else None,
    )
    if raise_on_failure and not attempt["ok"]:
        text = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
        raise RuntimeError(f"{path.name} failed ({attempt['status']}), see {log.name}\n{text[-1200:]}")
    return attempt


def _detect_lean_version(lean: str, cwd: Path, timeout: float | None = 30.0) -> str:
    try:
        out = subprocess.check_output(
            [lean, "--version"],
            cwd=str(cwd),
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        ).strip()
        return out.splitlines()[0] if out else "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _build_report(
    *,
    version: str,
    toolchain: str | None,
    start: int,
    count: int,
    chunk: int,
    runs: int,
    tier: str,
    param_diff: Mapping[str, Any],
    input_digests: Mapping[str, str],
    rows: Sequence[Mapping[str, Any]],
    variants: Sequence[str],
    policy: str,
    strict_audit: bool,
) -> dict[str, Any]:
    counts = schema.compute_sample_counts(rows)
    medians = schema.compute_medians(rows, variants=variants)
    return {
        "schema_version": schema.SCHEMA_VERSION,
        "source_schema_version": schema.SCHEMA_VERSION,
        "lean": version,
        "toolchain": toolchain,
        "platform": sys.platform,
        "start": start,
        "count": count,
        "chunk": chunk,
        "runs": runs,
        "tier": tier,
        "policy": policy,
        "strict_audit": strict_audit,
        "param_diff": dict(param_diff),
        "input_digests": dict(input_digests),
        "samples": list(rows),
        "median_peak_mib": medians,
        "counts": counts,
        "partial_failure": counts["failed"] > 0,
        "generated_at": _utc_now_iso(),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--count", type=int, default=64)
    parser.add_argument("--chunk", type=int, default=8)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--out", type=Path, default=Path("out"))
    parser.add_argument("--generate-only", action="store_true")
    parser.add_argument("--timeout", type=float, default=None, help="Per-attempt wall timeout in seconds")
    parser.add_argument("--lean", default=None, help="Path or command name for the Lean executable")
    parser.add_argument("--tier", default="local", help="Resource tier label recorded in metadata")
    parser.add_argument("--max-memory", type=int, default=None, help="Optional Lean -M RSS limit in MiB")
    parser.add_argument("--policy", choices=sorted(audit.POLICY_PRESETS), default="goldbach-ci")
    parser.add_argument("--strict-audit", action="store_true")
    parser.add_argument("--storage-ref", default=None, help="Optional local-only storage pointer written separately")
    args = parser.parse_args(argv)

    if args.start < 0 or not 0 < args.chunk < args.count or args.runs < 1:
        parser.error("require start >= 0, 0 < chunk < count and runs >= 1")
    if args.timeout is not None and args.timeout <= 0:
        parser.error("require --timeout > 0")
    if args.max_memory is not None and args.max_memory <= 0:
        parser.error("require --max-memory > 0")
    if args.out.exists() and not args.out.is_dir():
        parser.error("--out must be a directory")
    if args.out.exists() and any(args.out.iterdir()):
        parser.error("choose an empty output directory")

    args.out.mkdir(parents=True, exist_ok=True)
    prelude_path = Path(__file__).with_name("Range.lean")
    prelude_text = prelude_path.read_text(encoding="utf-8")

    variants = ("Whole", "Split")
    sources: dict[str, str] = {}
    input_digests: dict[str, str] = {"Range.lean": schema.sha256_text(prelude_text)}
    for name, chunk in [("Whole", args.count), ("Split", args.chunk)]:
        text = generate(args.start, args.count, chunk)
        path = args.out / f"{name}.lean"
        path.write_text(text, encoding="utf-8", newline="\n")
        sources[name] = text
        input_digests[f"{name}.lean"] = schema.sha256_text(text)

    if args.generate_only:
        return 0

    lean = args.lean or shutil.which("lean")
    if not lean:
        parser.error("Lean not found on PATH. Generated input files are available.")

    extra_args: list[str] = []
    param_diff: dict[str, Any] = {
        "threads": 1,
        "elab_async": False,
        "timeout_seconds": args.timeout,
        "max_memory_mib": args.max_memory,
    }
    if args.max_memory is not None:
        extra_args.extend(["-M", str(args.max_memory)])

    if args.storage_ref is not None:
        # Kept strictly outside report.json and summary.json (#3).
        schema.write_json_atomic(
            args.out / "local_manifest.json",
            {"storage_location": args.storage_ref, "note": "Local-only pointer; do not share."},
        )

    version = _detect_lean_version(lean, args.out)
    toolchain = _read_toolchain()
    rows: list[dict[str, Any]] = []
    baseline_axioms: list[str] | None = None

    for i in range(args.runs):
        order = ["Whole", "Split"] if i % 2 == 0 else ["Split", "Whole"]
        for name in order:
            run_dir = args.out / "runs" / f"r{i + 1:02d}_{name}"
            run_dir.mkdir(parents=True, exist_ok=True)
            src_copy = run_dir / f"{name}.lean"
            src_copy.write_text(sources[name], encoding="utf-8", newline="\n")

            attempt = measure(
                lean,
                src_copy,
                timeout=args.timeout,
                log_path=run_dir / f"{name}.log",
                olean_path=run_dir / f"{name}.olean",
                out_dir=args.out,
                phase="compile",
                extra_args=extra_args,
                source_text=sources[name],
                expected_start=args.start,
                expected_count=args.count,
                expected_prelude=prelude_text,
                policy=args.policy,
                strict_audit=args.strict_audit,
                baseline_axioms=baseline_axioms if name == "Split" else None,
                concurrency=1,
            )
            if name == "Whole" and baseline_axioms is None:
                ax_info = (attempt.get("audit") or {}).get("axiom_audit") or {}
                if isinstance(ax_info.get("axioms"), list):
                    baseline_axioms = list(ax_info["axioms"])

            row = {
                "run": i + 1,
                "variant": name,
                "tier": args.tier,
                "input_digest": input_digests[f"{name}.lean"],
                "param_diff": param_diff,
                **attempt,
            }
            schema.write_json_atomic(run_dir / "attempt.json", row)
            rows.append(row)

            # Persist report and shareable summary after every attempt so partial failures remain readable.
            report = _build_report(
                version=version,
                toolchain=toolchain,
                start=args.start,
                count=args.count,
                chunk=args.chunk,
                runs=args.runs,
                tier=args.tier,
                param_diff=param_diff,
                input_digests=input_digests,
                rows=rows,
                variants=variants,
                policy=args.policy,
                strict_audit=args.strict_audit,
            )
            schema.write_json_atomic(args.out / "report.json", report)
            schema.write_json_atomic(args.out / "summary.json", schema.build_shareable_summary(report))
            print(
                json.dumps(
                    {
                        "run": row["run"],
                        "variant": row["variant"],
                        "status": row["status"],
                        "ok": row["ok"],
                        "peak_mib": row["peak_mib"],
                        "seconds": row["seconds"],
                    }
                ),
                flush=True,
            )

    final_report = _build_report(
        version=version,
        toolchain=toolchain,
        start=args.start,
        count=args.count,
        chunk=args.chunk,
        runs=args.runs,
        tier=args.tier,
        param_diff=param_diff,
        input_digests=input_digests,
        rows=rows,
        variants=variants,
        policy=args.policy,
        strict_audit=args.strict_audit,
    )
    print("Median peak MiB", final_report["median_peak_mib"])
    return 1 if final_report["partial_failure"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
