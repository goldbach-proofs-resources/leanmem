"""Reproducible local author self-check CLI (#14)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any, Callable, Sequence

from . import audit, profile, runner, schema

RSS_VS_HARD_LIMIT_CAVEAT = (
    "Lean's `-M` flag periodically checks process RSS only. It does NOT cover total "
    "cgroup RAM + swap/ZRAM or page cache, and does NOT guarantee stopping before a "
    "kernel cgroup OOM kill or thrash-monitor abort. Keep wall timeouts and OS cgroup "
    "hard limits in place when testing."
)


def _lean_version(lean: str | None) -> str:
    if not lean:
        return "unknown"
    try:
        out = subprocess.check_output(
            [lean, "--version"], stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", timeout=20
        ).strip()
        return out.splitlines()[0] if out else "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def run_selfcheck(
    source_path: Path,
    out_dir: Path,
    *,
    lean: str | None = None,
    max_memory_mib: int | None = None,
    timeout: float | None = 120.0,
    disable_async: bool = True,
    run_profile: bool = False,
    policy: str = "goldbach-ci",
    strict_audit: bool = False,
    target_name: str | None = None,
    lean_version_override: str | None = None,
    measure_fn: Callable[[list[str], Path, Path], dict[str, Any]] | None = None,
    profile_measure_fn: Callable[[int, Path, Path, list[str], dict[str, str]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run a single-threaded reproducible local check on `source_path`."""
    if not source_path.is_file():
        raise FileNotFoundError(f"source file not found: {source_path.name}")
    exe = lean or shutil.which("lean")
    if measure_fn is None and not exe:
        raise FileNotFoundError("Lean executable not found on PATH")

    out_dir.mkdir(parents=True, exist_ok=True)
    source_text = source_path.read_text(encoding="utf-8")
    local_src = out_dir / source_path.name
    local_src.write_text(source_text, encoding="utf-8", newline="\n")
    log_path = out_dir / f"{source_path.stem}.log"
    olean_path = out_dir / f"{source_path.stem}.olean"

    flags = ["-j1"]
    if disable_async:
        flags.append("-DElab.async=false")
    if max_memory_mib is not None:
        flags.extend(["-M", str(max_memory_mib)])

    repro_cmd = " ".join(["lean", *flags, source_path.name])
    version = lean_version_override if lean_version_override is not None else _lean_version(exe)

    sg = audit.check_source_guards(source_text)
    if measure_fn is not None:
        res = measure_fn([exe or "lean", *flags, "-o", olean_path.name, local_src.name], local_src, log_path)
    else:
        assert exe is not None
        res = runner.run_command_measured(
            [exe, *flags, "-o", olean_path.name, local_src.name],
            cwd=out_dir,
            log_path=log_path,
            out_dir=out_dir,
            timeout=timeout,
            phase="compile",
            artifact_paths={"source": local_src, "olean": olean_path},
        )

    log_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else str(res.get("log_text", ""))
    parsed_axioms = audit.parse_print_axioms(log_text)
    axiom_audit: dict[str, Any] | None = None
    if target_name is not None:
        axiom_audit = audit.check_axioms(parsed_axioms, target_name=target_name, policy=policy, strict=strict_audit)
    elif parsed_axioms:
        per_target = {
            k: audit.check_axioms(parsed_axioms, target_name=k, policy=policy, strict=strict_audit)
            for k in sorted(parsed_axioms)
        }
        all_errors = [e for r in per_target.values() for e in r.get("errors", [])]
        all_axioms = sorted({a for r in per_target.values() for a in (r.get("axioms") or [])})
        axiom_audit = {
            "ok": all(r["ok"] for r in per_target.values()),
            "layer": "axiom_audit",
            "policy": policy,
            "strict": strict_audit or policy == "strict",
            "targets": per_target,
            "axioms": all_axioms,
            "errors": all_errors,
        }

    audit_ok = bool(sg["ok"] and (axiom_audit is None or axiom_audit["ok"]))

    heaviest_hint: dict[str, Any] | None = None
    profile_error: str | None = None
    if run_profile:
        try:
            prof = profile.profile_prefixes(
                source_path,
                out_dir / "profile",
                lean=exe,
                disable_async=disable_async,
                timeout=timeout,
                max_memory_mib=max_memory_mib,
                measure_fn=profile_measure_fn,
            )
            heaviest_hint = prof.get("heaviest_step") or prof.get("max_peak_step")
        except (profile.UnsupportedSyntaxError, OSError) as exc:
            profile_error = str(exc)

    report = {
        "schema_version": schema.SCHEMA_VERSION,
        "file": source_path.name,
        "source_digest": schema.sha256_text(source_text),
        "lean_version": version,
        "platform": sys.platform,
        "threads": 1,
        "disable_async": disable_async,
        "max_memory_mib": max_memory_mib,
        "timeout_seconds": timeout,
        "reproducible_command": repro_cmd,
        "ok": bool(res.get("ok")) and audit_ok,
        "status": str(res.get("status", "ok" if res.get("ok") else "unknown_termination")),
        "peak_mib": res.get("peak_mib"),
        "seconds": res.get("seconds"),
        "audit_ok": audit_ok,
        "source_guard": sg,
        "axiom_audit": axiom_audit,
        "heaviest_decl_hint": heaviest_hint,
        "profile_command_hint": f"python -m leanmem_pkg.profile {source_path.name} --out out/profile --disable-async",
        "profile_error": profile_error,
        "ci_policy_note": "CI compiles raw submissions as submitted and never rewrites author source automatically.",
        "rss_vs_hard_limit_caveat": RSS_VS_HARD_LIMIT_CAVEAT,
        "log": schema.sanitize_relpath(log_path, out_dir),
    }
    schema.write_json_atomic(out_dir / "selfcheck.json", report)
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--out", type=Path, default=Path("out/selfcheck"))
    parser.add_argument("--lean", default=None)
    parser.add_argument("-M", "--max-memory", type=int, default=None, help="Optional Lean -M RSS limit in MiB")
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--keep-async", action="store_true")
    parser.add_argument("--profile", action="store_true", help="Run declaration-prefix profile for heaviest decl hint")
    parser.add_argument("--target-name", default=None)
    parser.add_argument("--policy", choices=sorted(audit.POLICY_PRESETS), default="goldbach-ci")
    parser.add_argument("--strict-audit", action="store_true")
    args = parser.parse_args(argv)

    try:
        report = run_selfcheck(
            args.source,
            args.out,
            lean=args.lean,
            max_memory_mib=args.max_memory,
            timeout=args.timeout,
            disable_async=not args.keep_async,
            run_profile=args.profile,
            policy=args.policy,
            strict_audit=args.strict_audit,
            target_name=args.target_name,
        )
    except OSError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        return 2

    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
