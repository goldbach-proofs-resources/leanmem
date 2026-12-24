"""Untrusted external witness generator and Lean verification harness (#15)."""

from __future__ import annotations

import argparse
import json
from math import isqrt
from pathlib import Path
import re
import shutil
import sys
import time
from typing import Any, Callable, Sequence

from . import audit, runner, schema

SEMANTIC_NOTE = (
    "The Python generator is untrusted. Lean independently verifies candidate range "
    "(p < n), sum (p + q = n), `primeTrial`, and exact ordered interval coverage via "
    "`verifyInterval_sound`. `primeTrial` is the bounded Boolean trial-division function "
    "in Range.lean, NOT Mathlib's `Nat.Prime`, and establishes no claim about the "
    "unbounded Goldbach conjecture."
)

_LOCAL_IMPORT_RE = re.compile(r"^\s*import\s+(?:Init|Range|RangeSpec|Witness)\s*$")
_PRINT_AXIOMS_RE = re.compile(r"^\s*#print\s+axioms\b.*$")


def is_prime_trial(n: int) -> bool:
    """Mirror Range.lean's `primeTrial` (untrusted helper)."""
    if n < 2:
        return False
    for d in range(2, n):
        if n % d == 0:
            return False
    return True


def find_pair(i: int) -> tuple[int, int]:
    """Find a witness pair (p, q) with p + q = 2 * i + 4 and both `is_prime_trial`."""
    if i < 0:
        raise ValueError("index i must be >= 0")
    n = 2 * i + 4
    for p in range(2, n // 2 + 1):
        q = n - p
        if is_prime_trial(p) and is_prime_trial(q):
            return (p, q)
    raise ValueError(f"no witness pair found for i={i} (n={n})")


def generate_witnesses(start: int, count: int) -> dict[str, Any]:
    """Generate untrusted (p, q) witnesses for [start, start + count)."""
    if start < 0 or count < 0:
        raise ValueError("expected start >= 0 and count >= 0")
    t0 = time.perf_counter()
    pairs = [list(find_pair(i)) for i in range(start, start + count)]
    elapsed = round(time.perf_counter() - t0, 6)
    lean_list = format_witness_list(pairs)
    cert_bytes = len(lean_list.encode("utf-8"))
    return {
        "start": start,
        "count": count,
        "pairs": pairs,
        "search_seconds": elapsed,
        "certificate_bytes": cert_bytes,
        "trusted": False,
        "semantic_note": SEMANTIC_NOTE,
    }


def format_witness_list(pairs: Sequence[Sequence[int]]) -> str:
    items = ", ".join(f"({int(p)}, {int(q)})" for p, q in pairs)
    return f"[{items}]"


def verify_witnesses_python(start: int, count: int, pairs: Sequence[Sequence[int]]) -> dict[str, Any]:
    """Untrusted Python mirror of `Witness.lean`'s checks (never a substitute for Lean)."""
    errors: list[dict[str, Any]] = []
    if len(pairs) != count:
        errors.append({"reason": "length_mismatch", "expected": count, "actual": len(pairs)})
    for offset, pair in enumerate(pairs):
        if len(pair) != 2:
            errors.append({"index": start + offset, "reason": "malformed_pair"})
            continue
        p, q = int(pair[0]), int(pair[1])
        i = start + offset
        n = 2 * i + 4
        if not (0 <= p < n):
            errors.append({"index": i, "reason": "out_of_range", "p": p, "n": n})
        if q < 0 or p + q != n:
            errors.append({"index": i, "reason": "wrong_sum", "p": p, "q": q, "n": n})
        if not is_prime_trial(p) or not is_prime_trial(q):
            errors.append({"index": i, "reason": "not_prime", "p": p, "q": q})
    return {"ok": len(errors) == 0, "trusted": False, "errors": errors}


def _strip_for_inline(text: str) -> str:
    out: list[str] = []
    for line in text.replace("\r\n", "\n").splitlines():
        if _LOCAL_IMPORT_RE.match(line) or _PRINT_AXIOMS_RE.match(line):
            continue
        out.append(line)
    return "\n".join(out).strip()


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def generate_witness_lean(
    start: int,
    count: int,
    pairs: Sequence[Sequence[int]],
    *,
    chunk: int | None = None,
    standalone: bool = True,
    compact: bool = False,
) -> str:
    """Emit a Lean 4.36.0 file verifying `pairs` and proving `check exampleAt start count = true`."""
    if start < 0 or count < 0:
        raise ValueError("expected start >= 0 and count >= 0")
    if len(pairs) != count:
        raise ValueError("the witness list must have exactly count entries")
    if chunk is not None and chunk < 1:
        raise ValueError("chunk must be >= 1")
    root = _repo_root()
    if standalone:
        range_src = (root / "Range.lean").read_text(encoding="utf-8")
        spec_src = _strip_for_inline((root / "RangeSpec.lean").read_text(encoding="utf-8"))
        wit_src = _strip_for_inline((root / "Witness.lean").read_text(encoding="utf-8"))
        header = [range_src.rstrip(), "", spec_src, "", wit_src, ""]
        if compact:
            header.extend([_strip_for_inline((root / "CompactWitness.lean").read_text(encoding="utf-8")), ""])
    else:
        header = ["import Init", "import Range", "import RangeSpec", "import Witness", ""]
        if compact:
            header.extend(["import CompactWitness", ""])

    def verifier(lo: int, size: int, *, sound: bool = False) -> str:
        name = "verifyCompactInterval" if compact else "verifyInterval"
        if sound:
            name += "_sound"
        if compact:
            # Largest even sum in this piece. Lean verifies the strict square
            # bound for both candidates, independently of this Python estimate.
            name += f" {isqrt(2 * (lo + size) + 2)}"
        return f"{name} {lo} {size}"

    lines = header + ["namespace LeanMem", "set_option Elab.async false", ""]
    target = f"theorem result : check exampleAt {start} {count} = true := by"

    if chunk is None or chunk >= count or count == 0:
        wlist = format_witness_list(pairs)
        lines += [
            f"private def witnesses : List (Nat × Nat) := {wlist}",
            f"private theorem witnesses_ok : {verifier(start, count)} witnesses = true := by",
            "  decide +kernel",
            f"theorem result : check exampleAt {start} {count} = true :=",
            f"  {verifier(start, count, sound=True)} witnesses witnesses_ok",
        ]
    else:
        level = []
        for offset in range(0, count, chunk):
            lo = start + offset
            n = min(chunk, count - offset)
            sub_pairs = pairs[offset : offset + n]
            wname = f"wit_{lo}_{n}"
            okname = f"wit_ok_{lo}_{n}"
            pname = f"wpart_{lo}_{n}"
            lines += [
                f"private def {wname} : List (Nat × Nat) := {format_witness_list(sub_pairs)}",
                f"private theorem {okname} : {verifier(lo, n)} {wname} = true := by",
                "  decide +kernel",
                f"private theorem {pname} : check exampleAt {lo} {n} = true :=",
                f"  {verifier(lo, n, sound=True)} {wname} {okname}",
            ]
            level.append((lo, n, pname))
        while len(level) > 1:
            merged = []
            for i in range(0, len(level) - 1, 2):
                lo, a, left = level[i]
                _, b, right = level[i + 1]
                pname = f"wpart_{lo}_{a + b}"
                lines += [
                    f"private theorem {pname} : check exampleAt {lo} {a + b} = true :=",
                    f"  join exampleAt {lo} {a} {b} {left} {right}",
                ]
                merged.append((lo, a + b, pname))
            if len(level) % 2:
                merged.append(level[-1])
            level = merged
        lines += [target, f"  exact {level[0][2]}"]

    lines += ["#print axioms result", "end LeanMem", ""]
    return "\n".join(lines)


def compare_with_search(
    *,
    start: int,
    count: int,
    out_dir: Path,
    lean: str | None = None,
    chunk: int | None = None,
    compact: bool = False,
    timeout: float | None = None,
    policy: str = "goldbach-ci",
    measure_fn: Callable[[str, Path, Path], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compare kernel-search `exampleAt` check against untrusted-witness checking."""
    exe = lean or shutil.which("lean")
    if measure_fn is None and not exe:
        raise FileNotFoundError("Lean executable not found on PATH")

    root = _repo_root()
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    import leanmem as lm

    out_dir.mkdir(parents=True, exist_ok=True)
    cert = generate_witnesses(start, count)
    wit_src = generate_witness_lean(start, count, cert["pairs"], chunk=chunk, compact=compact)
    search_src = lm.generate(start, count, chunk if (chunk and chunk < count) else count)

    cert_json_path = out_dir / "witnesses.json"
    schema.write_json_atomic(cert_json_path, cert)

    def _run(label: str, src: str) -> dict[str, Any]:
        ldir = out_dir / label
        ldir.mkdir(parents=True, exist_ok=True)
        sfile = ldir / f"{label}.lean"
        lfile = ldir / f"{label}.log"
        ofile = ldir / f"{label}.olean"
        sfile.write_text(src, encoding="utf-8", newline="\n")
        if measure_fn is not None:
            return measure_fn(label, sfile, lfile)
        assert exe is not None
        return runner.run_command_measured(
            [exe, "-j1", "-o", ofile.name, sfile.name],
            cwd=ldir,
            log_path=lfile,
            out_dir=out_dir,
            timeout=timeout,
            phase="compile",
            artifact_paths={"source": sfile, "olean": ofile},
            audit_fn=lambda txt, s=src: audit.audit_source(
                s,
                log_text=txt,
                expected_start=start,
                expected_count=count,
                policy=policy,
                require_axiom_report=True,
            ),
        )

    search_res = _run("search", search_src)
    witness_res = _run("witness", wit_src)

    w_check_sec = witness_res.get("seconds")
    w_e2e = round(cert["search_seconds"] + float(w_check_sec), 6) if isinstance(w_check_sec, (int, float)) else None
    report = {
        "schema_version": schema.SCHEMA_VERSION,
        "start": start,
        "count": count,
        "chunk": chunk,
        "certificate_bytes": cert["certificate_bytes"],
        "witness_search_seconds": cert["search_seconds"],
        "search": {
            "ok": bool(search_res.get("ok")),
            "status": search_res.get("status"),
            "peak_mib": search_res.get("peak_mib"),
            "seconds": search_res.get("seconds"),
            "source_bytes": len(search_src.encode("utf-8")),
        },
        "witness": {
            "verifier": "verifyCompactInterval" if compact else "verifyInterval",
            "ok": bool(witness_res.get("ok")),
            "status": witness_res.get("status"),
            "peak_mib": witness_res.get("peak_mib"),
            "check_seconds": w_check_sec,
            "search_seconds": cert["search_seconds"],
            "end_to_end_seconds": w_e2e,
            "certificate_bytes": cert["certificate_bytes"],
            "source_bytes": len(wit_src.encode("utf-8")),
        },
        "semantic_note": SEMANTIC_NOTE,
    }
    schema.write_json_atomic(out_dir / "witness_compare.json", report)
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="subcmd", required=True)

    p_gen = sub.add_parser("generate", help="Generate witness pairs and optional Lean file")
    p_gen.add_argument("--start", type=int, default=0)
    p_gen.add_argument("--count", type=int, required=True)
    p_gen.add_argument("--chunk", type=int, default=None)
    p_gen.add_argument("--out-lean", type=Path, default=None)
    p_gen.add_argument("--out-json", type=Path, default=None)
    p_gen.add_argument("--import-only", action="store_true")

    p_cmp = sub.add_parser("compare", help="Compare kernel search vs witness check")
    p_cmp.add_argument("--start", type=int, default=0)
    p_cmp.add_argument("--count", type=int, required=True)
    p_cmp.add_argument("--chunk", type=int, default=None)
    p_cmp.add_argument("--out", type=Path, required=True)
    p_cmp.add_argument("--lean", default=None)
    p_cmp.add_argument("--timeout", type=float, default=None)
    for subparser in (p_gen, p_cmp):
        subparser.add_argument("--compact", action="store_true",
                               help="Check trial divisors up to a Lean-verified square bound")

    args = parser.parse_args(argv)
    if args.subcmd == "generate":
        cert = generate_witnesses(args.start, args.count)
        if args.out_json is not None:
            schema.write_json_atomic(args.out_json, cert)
        if args.out_lean is not None:
            src = generate_witness_lean(
                args.start,
                args.count,
                cert["pairs"],
                chunk=args.chunk,
                standalone=not args.import_only,
                compact=args.compact,
            )
            args.out_lean.parent.mkdir(parents=True, exist_ok=True)
            args.out_lean.write_text(src, encoding="utf-8", newline="\n")
        print(json.dumps(cert, indent=2))
        return 0

    report = compare_with_search(
        start=args.start,
        count=args.count,
        out_dir=args.out,
        lean=args.lean,
        chunk=args.chunk,
        compact=args.compact,
        timeout=args.timeout,
    )
    print(json.dumps(report, indent=2))
    return 0 if (report["search"]["ok"] and report["witness"]["ok"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
