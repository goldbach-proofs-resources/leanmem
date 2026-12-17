"""Chunk-size sweep, Pareto frontier, and budget-constrained selection (#13)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import statistics
import sys
from typing import Any, Callable, Mapping, Sequence

from . import audit, profile, runner, schema


def normalize_chunk_candidates(count: int, chunks: Sequence[int]) -> tuple[list[int], list[dict[str, Any]]]:
    """Deduplicate chunk candidates and collapse any chunk >= count to monolithic `count`."""
    if count < 1:
        raise ValueError("count must be >= 1")
    effective: list[int] = []
    seen: set[int] = set()
    skipped: list[dict[str, Any]] = []
    for c in chunks:
        if c < 1:
            raise ValueError(f"chunk size must be >= 1, got {c}")
        if c >= count:
            if count in seen:
                skipped.append(
                    {
                        "requested_chunk": c,
                        "equivalent_to": count,
                        "reason": "equivalent_to_monolithic" if c > count else "duplicate",
                    }
                )
            else:
                if c > count:
                    skipped.append(
                        {
                            "requested_chunk": c,
                            "equivalent_to": count,
                            "reason": "collapsed_to_monolithic",
                        }
                    )
                seen.add(count)
                effective.append(count)
        else:
            if c in seen:
                skipped.append({"requested_chunk": c, "equivalent_to": c, "reason": "duplicate"})
            else:
                seen.add(c)
                effective.append(c)
    return effective, skipped


def count_declarations(lean_source: str) -> int:
    """Count declaration commands using the Lean command splitter."""
    cmds = profile.split_lean_commands(lean_source)
    decl_kinds = {
        "def",
        "theorem",
        "lemma",
        "abbrev",
        "opaque",
        "axiom",
        "instance",
        "structure",
        "class",
        "inductive",
        "coinductive",
        "example",
        "mutual",
    }
    return sum(1 for c in cmds if c.kind in decl_kinds)


def _is_eligible_for_pareto(entry: Mapping[str, Any]) -> bool:
    return (
        bool(entry.get("ok"))
        and entry.get("audit_status") == "ok"
        and isinstance(entry.get("peak_mib"), (int, float))
        and not isinstance(entry.get("peak_mib"), bool)
        and float(entry["peak_mib"]) > 0.0
        and isinstance(entry.get("seconds"), (int, float))
        and not isinstance(entry.get("seconds"), bool)
    )


def compute_pareto_frontier(entries: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Return non-dominated passing audited entries sorted by (peak_mib, seconds)."""
    eligible = [dict(e) for e in entries if _is_eligible_for_pareto(e)]
    frontier: list[dict[str, Any]] = []
    for a in eligible:
        ap, at = float(a["peak_mib"]), float(a["seconds"])
        dominated = False
        for b in eligible:
            if a is b:
                continue
            bp, bt = float(b["peak_mib"]), float(b["seconds"])
            if bp <= ap and bt <= at and (bp < ap or bt < at):
                dominated = True
                break
        if not dominated:
            frontier.append(a)
    frontier.sort(key=lambda e: (float(e["peak_mib"]), float(e["seconds"]), int(e.get("chunk", 0))))
    return frontier


def select_best_within_budget(
    entries: Sequence[Mapping[str, Any]],
    budget_mib: float | None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Annotate candidates with rejection_reason and pick fastest feasible option."""
    annotated: list[dict[str, Any]] = []
    feasible_pool: list[dict[str, Any]] = []
    for raw in entries:
        e = dict(raw)
        if not e.get("ok"):
            e["within_budget"] = False
            e["rejection_reason"] = f"failed:{e.get('status', 'unknown_termination')}"
        elif e.get("audit_status") != "ok":
            e["within_budget"] = False
            e["rejection_reason"] = f"audit_failed:{e.get('audit_status', 'unknown')}"
        elif e.get("peak_mib") is None or float(e["peak_mib"]) <= 0.0:
            e["within_budget"] = False
            e["rejection_reason"] = "missing_peak_metric"
        elif e.get("seconds") is None:
            e["within_budget"] = False
            e["rejection_reason"] = "missing_time_metric"
        elif budget_mib is not None and float(e["peak_mib"]) > budget_mib:
            e["within_budget"] = False
            e["rejection_reason"] = (
                f"exceeds_budget_mib ({e['peak_mib']} > {budget_mib})"
            )
        else:
            e["within_budget"] = True
            e["rejection_reason"] = None
            feasible_pool.append(e)
        annotated.append(e)

    if not feasible_pool:
        return None, annotated

    # Lowest wall time first; break ties by lower peak, then larger chunk.
    feasible_pool.sort(key=lambda e: (float(e["seconds"]), float(e["peak_mib"]), -int(e.get("chunk", 0))))
    return dict(feasible_pool[0]), annotated


def run_sweep(
    *,
    start: int,
    count: int,
    chunks: Sequence[int],
    out_dir: Path,
    lean: str | None = None,
    runs: int = 1,
    timeout: float | None = None,
    budget_mib: float | None = None,
    policy: str = "goldbach-ci",
    strict_audit: bool = False,
    measure_fn: Callable[[int, int, Path, Path], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Sweep candidate chunk sizes including monolithic baseline."""
    if runs < 1:
        raise ValueError("runs must be >= 1")
    effective_chunks, skipped = normalize_chunk_candidates(count, chunks)
    exe = lean or shutil.which("lean")
    if measure_fn is None and not exe:
        raise FileNotFoundError("Lean executable not found on PATH")

    root = Path(__file__).resolve().parent.parent
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    import leanmem as lm

    prelude_text = (root / "Range.lean").read_text(encoding="utf-8")
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_entries: list[dict[str, Any]] = []

    for chunk in effective_chunks:
        label = "monolithic" if chunk == count else f"chunk_{chunk}"
        src = lm.generate(start, count, chunk)
        cdir = out_dir / label
        cdir.mkdir(parents=True, exist_ok=True)
        src_path = cdir / "Check.lean"
        src_path.write_text(src, encoding="utf-8", newline="\n")
        decl_count = count_declarations(src)
        source_bytes = len(src.encode("utf-8"))
        tail = count % chunk if chunk < count else 0

        peaks: list[float] = []
        secs: list[float] = []
        olean_bytes: int | None = None
        last_status = "ok"
        all_ok = True
        audit_ok_all = True
        audit_errors: list[str] = []

        for r in range(1, runs + 1):
            rdir = cdir / f"r{r:02d}"
            rdir.mkdir(parents=True, exist_ok=True)
            rsrc = rdir / "Check.lean"
            rsrc.write_text(src, encoding="utf-8", newline="\n")
            rlog = rdir / "Check.log"
            rolean = rdir / "Check.olean"
            if measure_fn is not None:
                res = measure_fn(chunk, r, rsrc, rlog)
            else:
                assert exe is not None
                res = runner.run_command_measured(
                    [exe, "-j1", "-o", rolean.name, rsrc.name],
                    cwd=rdir,
                    log_path=rlog,
                    out_dir=out_dir,
                    timeout=timeout,
                    phase="compile",
                    artifact_paths={"source": rsrc, "olean": rolean},
                    audit_fn=lambda txt, s=src: audit.audit_source(
                        s,
                        log_text=txt,
                        expected_start=start,
                        expected_count=count,
                        expected_prelude=prelude_text,
                        policy=policy,
                        strict=strict_audit,
                    ),
                )
            if not res.get("ok"):
                all_ok = False
                last_status = str(res.get("status", "unknown_termination"))
            if "audit" in res and isinstance(res["audit"], Mapping):
                if not res["audit"].get("ok"):
                    audit_ok_all = False
                    audit_errors.extend(str(x) for x in res["audit"].get("errors", []))
            elif "audit_ok" in res and not res["audit_ok"]:
                audit_ok_all = False
            p = res.get("peak_mib")
            if isinstance(p, (int, float)) and not isinstance(p, bool) and float(p) > 0:
                peaks.append(float(p))
            s_val = res.get("seconds")
            if isinstance(s_val, (int, float)) and not isinstance(s_val, bool):
                secs.append(float(s_val))
            if rolean.is_file():
                olean_bytes = rolean.stat().st_size
            elif isinstance(res.get("olean_bytes"), int):
                olean_bytes = int(res["olean_bytes"])

        med_peak = round(statistics.median(peaks), 2) if (all_ok and peaks) else None
        med_sec = round(statistics.median(secs), 3) if secs else None
        audit_status = "ok" if (all_ok and audit_ok_all) else ("failed" if not audit_ok_all else "skipped_on_failure")
        raw_entries.append(
            {
                "chunk": chunk,
                "label": label,
                "is_monolithic": chunk == count,
                "has_tail": tail != 0,
                "tail_size": tail,
                "runs": runs,
                "ok": all_ok,
                "status": "ok" if all_ok else last_status,
                "audit_status": audit_status,
                "audit_errors": audit_errors,
                "peak_mib": med_peak,
                "seconds": med_sec,
                "decl_count": decl_count,
                "source_bytes": source_bytes,
                "olean_bytes": olean_bytes,
                "output_bytes": olean_bytes if olean_bytes is not None else source_bytes,
            }
        )

    frontier = compute_pareto_frontier(raw_entries)
    frontier_chunks = {int(f["chunk"]) for f in frontier}
    selected, annotated = select_best_within_budget(raw_entries, budget_mib)
    for e in annotated:
        e["on_pareto_frontier"] = int(e["chunk"]) in frontier_chunks

    report = {
        "schema_version": schema.SCHEMA_VERSION,
        "start": start,
        "count": count,
        "requested_chunks": list(chunks),
        "effective_chunks": effective_chunks,
        "skipped": skipped,
        "runs": runs,
        "timeout_seconds": timeout,
        "budget_mib": budget_mib,
        "candidates": annotated,
        "pareto_frontier": frontier,
        "feasible": selected is not None,
        "selected": selected,
        "message": (
            f"Selected {selected['label']} (chunk={selected['chunk']}, peak={selected['peak_mib']} MiB, seconds={selected['seconds']}s)."
            if selected is not None
            else "No candidate chunk satisfies the memory budget, execution, and audit requirements."
        ),
    }
    schema.write_json_atomic(out_dir / "sweep_report.json", report)
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--count", type=int, required=True)
    parser.add_argument("--chunks", type=int, nargs="+", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--lean", default=None)
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=None)
    parser.add_argument("--budget-mib", type=float, default=None)
    parser.add_argument("--policy", choices=sorted(audit.POLICY_PRESETS), default="goldbach-ci")
    parser.add_argument("--strict-audit", action="store_true")
    args = parser.parse_args(argv)

    report = run_sweep(
        start=args.start,
        count=args.count,
        chunks=args.chunks,
        out_dir=args.out,
        lean=args.lean,
        runs=args.runs,
        timeout=args.timeout,
        budget_mib=args.budget_mib,
        policy=args.policy,
        strict_audit=args.strict_audit,
    )
    print(json.dumps(report, indent=2))
    return 0 if report["feasible"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
