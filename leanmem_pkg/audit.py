"""Target, context, source-guard, and axiom audit aligned with goldbach-ci (#2)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
from typing import Any, Iterable, Mapping, Sequence

from ._lean_lex import LeanLexError, strip_lean_comments_and_strings

GOLDBACH_CI_ALLOWED_AXIOMS = frozenset({"propext", "Classical.choice", "Quot.sound"})
PROPEXT_ONLY_AXIOMS = frozenset({"propext"})
STRICT_ALLOWED_AXIOMS: frozenset[str] = frozenset()

POLICY_PRESETS: dict[str, frozenset[str]] = {
    "goldbach-ci": GOLDBACH_CI_ALLOWED_AXIOMS,
    "propext-only": PROPEXT_ONLY_AXIOMS,
    "strict": STRICT_ALLOWED_AXIOMS,
}

ALWAYS_FORBIDDEN_AXIOMS = frozenset(
    {
        "sorryAx",
        "Lean.trustCompiler",
        "Lean.ofReduceBool",
        "Lean.ofReduceNat",
        "Lean.reduceBool",
        "Lean.reduceNat",
    }
)

_FORBIDDEN_TOKEN_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("native_decide", re.compile(r"\bnative_decide\b")),
    ("bv_decide", re.compile(r"\bbv_decide\b")),
    ("ofReduce", re.compile(r"\b(?:Lean\.)?ofReduce(?:Bool|Nat)?\b")),
    ("reduceNat", re.compile(r"\b(?:Lean\.)?reduceNat\b")),
    ("reduceBool", re.compile(r"\b(?:Lean\.)?reduceBool\b")),
    ("sorry", re.compile(r"\bsorry\b")),
    ("sorryAx", re.compile(r"\bsorryAx\b")),
    ("trustCompiler", re.compile(r"\b(?:Lean\.)?trustCompiler\b")),
    ("custom_axiom_decl", re.compile(r"(?:^|[\s;])axiom\s+([A-Za-z_«][A-Za-z0-9_.'»]*)")),
    ("implemented_by", re.compile(r"\bimplemented_by\b")),
    ("extern_attr", re.compile(r"@\[[^\]]*\bextern\b[^\]]*\]")),
    ("unsafe_decl", re.compile(r"\bunsafe\b")),
    ("skip_kernel_tc", re.compile(r"\bdebug\.skipKernelTC\b")),
)

_NO_AXIOMS_RE = re.compile(r"^'([^']+)'\s+does not depend on any axioms\s*$")
_WITH_AXIOMS_RE = re.compile(r"^'([^']+)'\s+depends on axioms:\s*\[([^\]]*)\]\s*$")

_THEOREM_HEAD_RE = re.compile(
    r"^[ \t]*(?:(private|protected)\s+)?theorem\s+([A-Za-z_][A-Za-z0-9_.'`]*)\b",
    re.MULTILINE,
)
_NEXT_DECL_RE = re.compile(
    r"\n(?:private|protected|theorem|lemma|def|abbrev|inductive|structure|class|"
    r"instance|example|axiom|opaque|namespace|section|end|#print|#check|#eval)\b"
)
_PROTECTED_DEFS = ("check", "check_add", "join", "primeTrial", "exampleAt")


class AuditReadError(OSError):
    """Raised explicitly when an audited source, prelude, or log cannot be read."""


def _read_utf8_strict(path: Path, label: str) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        detail = exc.strerror or type(exc).__name__
        raise AuditReadError(f"failed to read {label}: {detail}") from exc


def _normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def check_source_guards(source: str) -> dict[str, Any]:
    """Layer 1: source-level forbidden-construct scan on comment/string-stripped code."""
    try:
        stripped = strip_lean_comments_and_strings(source, strict=True)
    except LeanLexError as exc:
        return {
            "ok": False,
            "layer": "source_guard",
            "findings": [{"rule": "lex_error", "token": "", "line": 1, "snippet": str(exc)}],
            "errors": [str(exc)],
        }

    findings: list[dict[str, Any]] = []
    raw_lines = source.splitlines()
    for lineno, line in enumerate(stripped.splitlines(), start=1):
        for rule_name, pattern in _FORBIDDEN_TOKEN_RULES:
            for match in pattern.finditer(line):
                snippet = raw_lines[lineno - 1].strip() if lineno - 1 < len(raw_lines) else ""
                findings.append(
                    {
                        "rule": rule_name,
                        "token": match.group(0).strip(),
                        "line": lineno,
                        "snippet": snippet[:160],
                    }
                )

    errors = [f"line {f['line']}: forbidden {f['rule']} ({f['token']})" for f in findings]
    return {
        "ok": len(findings) == 0,
        "layer": "source_guard",
        "findings": findings,
        "errors": errors,
    }


def parse_print_axioms(log_text: str) -> dict[str, list[str]]:
    """Parse Lean 4 `#print axioms` output into `{decl_name: [axioms]}`."""
    parsed: dict[str, list[str]] = {}
    for raw_line in log_text.splitlines():
        line = raw_line.strip()
        m_none = _NO_AXIOMS_RE.match(line)
        if m_none:
            parsed[m_none.group(1)] = []
            continue
        m_some = _WITH_AXIOMS_RE.match(line)
        if m_some:
            body = m_some.group(2).strip()
            axioms = [tok.strip() for tok in body.split(",") if tok.strip()] if body else []
            parsed[m_some.group(1)] = axioms
    return parsed


def check_axioms(
    parsed_or_log: Mapping[str, Sequence[str]] | str,
    *,
    target_name: str = "LeanMem.result",
    allowed_axioms: Iterable[str] | None = None,
    policy: str = "goldbach-ci",
    strict: bool = False,
    baseline_axioms: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Layer 2: verify kernel transitive axioms from `#print axioms` output."""
    if isinstance(parsed_or_log, str):
        parsed = parse_print_axioms(parsed_or_log)
    else:
        parsed = {k: list(v) for k, v in parsed_or_log.items()}

    if allowed_axioms is not None:
        allowed = frozenset(allowed_axioms)
    elif strict:
        allowed = STRICT_ALLOWED_AXIOMS
    elif policy in POLICY_PRESETS:
        allowed = POLICY_PRESETS[policy]
    else:
        raise ValueError(f"unknown audit policy: {policy!r}")

    effective_strict = strict or policy == "strict"

    if target_name not in parsed:
        # Also allow unqualified match only if uniquely present.
        suffix_matches = [k for k in parsed if k.endswith("." + target_name) or k == target_name]
        if len(suffix_matches) == 1:
            resolved_target = suffix_matches[0]
        else:
            return {
                "ok": False,
                "layer": "axiom_audit",
                "target": target_name,
                "policy": policy,
                "strict": effective_strict,
                "missing_report": True,
                "axioms": None,
                "allowed_axioms": sorted(allowed),
                "disallowed": [],
                "forbidden_hits": [],
                "diff": None,
                "notes": [],
                "errors": [f"missing #print axioms output for {target_name!r}"],
            }
    else:
        resolved_target = target_name

    found = frozenset(parsed[resolved_target])
    forbidden_hits = sorted(found & ALWAYS_FORBIDDEN_AXIOMS)
    disallowed = sorted((found - allowed) | (found & ALWAYS_FORBIDDEN_AXIOMS))

    diff: dict[str, list[str]] | None = None
    notes: list[str] = []
    if baseline_axioms is not None:
        base = frozenset(baseline_axioms)
        added = sorted(found - base)
        removed = sorted(base - found)
        diff = {"added": added, "removed": removed}
        if added and not disallowed:
            notes.append(
                f"extra axioms relative to baseline permitted by policy {policy!r}: {', '.join(added)}"
            )

    errors: list[str] = []
    if disallowed:
        errors.append(f"disallowed axiom(s) for {resolved_target}: {', '.join(disallowed)}")
    if effective_strict and diff and diff["added"]:
        extra_non_dup = [a for a in diff["added"] if a not in disallowed]
        if extra_non_dup:
            errors.append(
                f"strict mode rejects added axiom(s) vs baseline: {', '.join(extra_non_dup)}"
            )

    return {
        "ok": len(errors) == 0,
        "layer": "axiom_audit",
        "target": resolved_target,
        "policy": policy,
        "strict": effective_strict,
        "missing_report": False,
        "axioms": sorted(found),
        "allowed_axioms": sorted(allowed),
        "disallowed": disallowed,
        "forbidden_hits": forbidden_hits,
        "diff": diff,
        "notes": notes,
        "errors": errors,
    }


def _find_active_namespace(stripped_prefix: str) -> str:
    stack: list[str] = []
    for raw in stripped_prefix.splitlines():
        line = raw.strip()
        m_ns = re.match(r"^namespace\s+([A-Za-z_][A-Za-z0-9_.]*)\s*$", line)
        if m_ns:
            stack.append(m_ns.group(1))
            continue
        m_sec = re.match(r"^section(?:\s+([A-Za-z_][A-Za-z0-9_.]*))?\s*$", line)
        if m_sec:
            stack.append("")
            continue
        m_end = re.match(r"^end(?:\s+([A-Za-z_][A-Za-z0-9_.]*))?\s*$", line)
        if m_end and stack:
            stack.pop()
    return ".".join(part for part in stack if part)


def check_target_and_context(
    source: str,
    *,
    expected_start: int | None = None,
    expected_count: int | None = None,
    expected_predicate: str = "exampleAt",
    expected_target_expr: str | None = None,
    expected_prelude: str | None = None,
    target_name: str = "result",
    expected_namespace: str | None = "LeanMem",
    protected_defs: Sequence[str] = _PROTECTED_DEFS,
) -> dict[str, Any]:
    """Layer 3 (static): verify unmodified prelude/context and exact target signature."""
    errors: list[str] = []
    src_norm = source.replace("\r\n", "\n")

    body_after_prelude = src_norm
    if expected_prelude is not None:
        pre_norm = expected_prelude.replace("\r\n", "\n").rstrip("\n")
        if not src_norm.startswith(pre_norm):
            errors.append("prelude/context does not match expected Range.lean exactly")
        else:
            body_after_prelude = src_norm[len(pre_norm) :]

    try:
        stripped = strip_lean_comments_and_strings(src_norm, strict=True)
        stripped_body = strip_lean_comments_and_strings(body_after_prelude, strict=True)
    except LeanLexError as exc:
        return {
            "ok": False,
            "layer": "target_context",
            "errors": [str(exc)],
            "found_target": None,
            "expected_target": expected_target_expr,
        }

    # Detect shadowing / redefinition of protected helper definitions after prelude.
    if expected_prelude is not None:
        for name in protected_defs:
            pat = re.compile(
                rf"^[ \t]*(?:(?:private|protected|local|scoped|noncomputable|partial|unsafe)\s+)*"
                rf"(?:def|theorem|lemma|abbrev|opaque|axiom|instance|notation)\s+{re.escape(name)}\b",
                re.MULTILINE,
            )
            if pat.search(stripped_body):
                errors.append(f"redefinition or shadowing of protected symbol {name!r}")

    if expected_target_expr is None and expected_start is not None and expected_count is not None:
        expected_target_expr = f"check {expected_predicate} {expected_start} {expected_count} = true"

    matches: list[dict[str, Any]] = []
    for m in _THEOREM_HEAD_RE.finditer(stripped):
        visibility = m.group(1) or "public"
        name = m.group(2)
        if name != target_name and not (expected_namespace and name == f"{expected_namespace}.{target_name}"):
            continue
        tail = stripped[m.end() :]
        next_m = _NEXT_DECL_RE.search(tail)
        window = tail[: next_m.start()] if next_m else tail
        assign_idx = window.find(":=")
        if assign_idx != -1:
            header = window[:assign_idx].strip()
        else:
            pipe_idx = window.find("\n  |")
            header = (window[:pipe_idx] if pipe_idx != -1 else window).strip()
        ns = _find_active_namespace(stripped[: m.start()])
        matches.append({"visibility": visibility, "name": name, "header": header, "namespace": ns})

    found_target: str | None = None
    if expected_target_expr is not None:
        if len(matches) == 0:
            errors.append(f"missing target theorem {target_name!r}")
        elif len(matches) > 1:
            errors.append(f"multiple declarations named {target_name!r}")
        else:
            info = matches[0]
            if info["visibility"] == "private":
                errors.append(f"target theorem {target_name!r} must not be private")
            header = info["header"]
            if not header.startswith(":"):
                errors.append(
                    f"target theorem {target_name!r} has unexpected binders/hypotheses: {header!r}"
                )
            else:
                found_target = _normalize_ws(header[1:])
                exp_norm = _normalize_ws(expected_target_expr)
                if found_target != exp_norm:
                    errors.append(f"target type mismatch: got {found_target!r}, expected {exp_norm!r}")
            if expected_namespace:
                qual_ok = (
                    info["name"] == f"{expected_namespace}.{target_name}"
                    or (info["name"] == target_name and info["namespace"] == expected_namespace)
                )
                if not qual_ok:
                    errors.append(
                        f"target namespace mismatch: got {info['namespace']!r}, expected {expected_namespace!r}"
                    )

        # Ensure `#print axioms` inspects the target declaration itself.
        qual = f"{expected_namespace}.{target_name}" if expected_namespace else target_name
        print_re = re.compile(
            rf"^[ \t]*#print\s+axioms\s+(?:{re.escape(target_name)}|{re.escape(qual)})\s*$",
            re.MULTILINE,
        )
        if not print_re.search(stripped):
            errors.append(f"missing `#print axioms {target_name}` statement in source")

    return {
        "ok": len(errors) == 0,
        "layer": "target_context",
        "found_target": found_target,
        "expected_target": expected_target_expr,
        "errors": errors,
        "note": (
            "Static source check only; compile the generated typecheck snippet with Lean "
            "and run independent replay (e.g., Leck) for authoritative verification."
        ),
    }


def generate_typecheck_snippet(
    module_name: str,
    target_qualname: str,
    expected_type: str,
    *,
    extra_imports: Sequence[str] = (),
) -> str:
    """Emit a Lean file that checks the exact exported theorem type and axioms."""
    lines = ["import Init"]
    for mod in extra_imports:
        lines.append(f"import {mod}")
    lines.append(f"import {module_name}")
    lines.append("")
    lines.append(f"example : {expected_type} := @{target_qualname}")
    lines.append(f"#print axioms {target_qualname}")
    lines.append("")
    return "\n".join(lines)


def audit_source(
    source: str,
    *,
    log_text: str | None = None,
    expected_start: int | None = None,
    expected_count: int | None = None,
    expected_predicate: str = "exampleAt",
    expected_target_expr: str | None = None,
    expected_prelude: str | None = None,
    target_name: str = "result",
    expected_namespace: str | None = "LeanMem",
    policy: str = "goldbach-ci",
    strict: bool = False,
    allowed_axioms: Iterable[str] | None = None,
    baseline_axioms: Iterable[str] | None = None,
    require_axiom_report: bool = True,
) -> dict[str, Any]:
    """Run source guard, target/context check, and (when provided) axiom audit."""
    sg = check_source_guards(source)
    tc = check_target_and_context(
        source,
        expected_start=expected_start,
        expected_count=expected_count,
        expected_predicate=expected_predicate,
        expected_target_expr=expected_target_expr,
        expected_prelude=expected_prelude,
        target_name=target_name,
        expected_namespace=expected_namespace,
    )
    qual = f"{expected_namespace}.{target_name}" if expected_namespace else target_name

    if log_text is not None:
        ax = check_axioms(
            log_text,
            target_name=qual,
            allowed_axioms=allowed_axioms,
            policy=policy,
            strict=strict,
            baseline_axioms=baseline_axioms,
        )
        ax_ran = True
    else:
        ax = {
            "ok": False,
            "layer": "axiom_audit",
            "status": "not_run",
            "missing_report": True,
            "errors": ["axiom audit not run (no Lean log supplied)"] if require_axiom_report else [],
        }
        ax_ran = False

    errors = list(sg["errors"]) + list(tc["errors"]) + list(ax.get("errors", []))
    verified = sg["ok"] and tc["ok"] and ax_ran and bool(ax["ok"])
    ok = verified if require_axiom_report else (sg["ok"] and tc["ok"] and (not ax_ran or bool(ax["ok"])))

    return {
        "ok": ok,
        "verified": verified,
        "policy": policy,
        "strict": strict or policy == "strict",
        "source_guard": sg,
        "target_context": tc,
        "axiom_audit": ax,
        "errors": errors,
    }


def audit_file(
    source_path: Path,
    *,
    log_path: Path | None = None,
    prelude_path: Path | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Read files strictly (raising AuditReadError on failure) and audit them."""
    source = _read_utf8_strict(source_path, f"source {source_path.name}")
    log_text = _read_utf8_strict(log_path, f"log {log_path.name}") if log_path is not None else None
    prelude = _read_utf8_strict(prelude_path, f"prelude {prelude_path.name}") if prelude_path is not None else None
    return audit_source(source, log_text=log_text, expected_prelude=prelude, **kwargs)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--log", type=Path, default=None)
    parser.add_argument("--prelude", type=Path, default=None)
    parser.add_argument("--start", type=int, default=None)
    parser.add_argument("--count", type=int, default=None)
    parser.add_argument("--predicate", default="exampleAt")
    parser.add_argument("--target-name", default="result")
    parser.add_argument("--namespace", default="LeanMem")
    parser.add_argument("--target-expr", default=None)
    parser.add_argument("--policy", choices=sorted(POLICY_PRESETS), default="goldbach-ci")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--no-require-axioms", action="store_true")
    parser.add_argument("--emit-check-snippet", type=Path, default=None)
    parser.add_argument("--module-name", default=None)
    args = parser.parse_args(argv)

    ns = args.namespace or None
    try:
        report = audit_file(
            args.source,
            log_path=args.log,
            prelude_path=args.prelude,
            expected_start=args.start,
            expected_count=args.count,
            expected_predicate=args.predicate,
            expected_target_expr=args.target_expr,
            target_name=args.target_name,
            expected_namespace=ns,
            policy=args.policy,
            strict=args.strict,
            require_axiom_report=not args.no_require_axioms,
        )
    except AuditReadError as exc:
        print(json.dumps({"ok": False, "verified": False, "errors": [str(exc)]}, indent=2))
        return 2

    if args.emit_check_snippet is not None:
        mod = args.module_name or args.source.stem
        qual = f"{ns}.{args.target_name}" if ns else args.target_name
        exp = args.target_expr
        if exp is None and args.start is not None and args.count is not None:
            exp = f"LeanMem.check LeanMem.{args.predicate} {args.start} {args.count} = true"
        if exp is None:
            print(json.dumps({"ok": False, "errors": ["--emit-check-snippet requires --target-expr or --start/--count"]}))
            return 2
        args.emit_check_snippet.write_text(generate_typecheck_snippet(mod, qual, exp), encoding="utf-8")

    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
