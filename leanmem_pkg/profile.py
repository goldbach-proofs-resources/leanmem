"""Lean declaration-boundary command splitter and progressive prefix profiler (#10)."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import re
import shutil
import sys
from typing import Any, Callable, Mapping, Sequence

from . import audit, runner, schema
from ._lean_lex import LeanLexError, strip_lean_comments_and_strings


class UnsupportedSyntaxError(ValueError):
    """Raised when a Lean file uses syntax that cannot be safely split at boundaries."""


_CMD_STARTERS = frozenset(
    {
        "import",
        "prelude",
        "module",
        "def",
        "theorem",
        "lemma",
        "abbrev",
        "opaque",
        "axiom",
        "example",
        "instance",
        "structure",
        "class",
        "inductive",
        "coinductive",
        "namespace",
        "section",
        "end",
        "open",
        "variable",
        "universe",
        "universes",
        "attribute",
        "set_option",
        "export",
        "protected",
        "private",
        "noncomputable",
        "partial",
        "unsafe",
        "scoped",
        "local",
        "include",
        "omit",
        "deriving",
        "notation",
        "prefix",
        "infix",
        "infixl",
        "infixr",
        "postfix",
        "macro",
        "macro_rules",
        "syntax",
        "declare_syntax_cat",
        "elab",
        "elab_rules",
        "initialize",
        "builtin_initialize",
        "mutual",
        "#check",
        "#eval",
        "#print",
        "#reduce",
        "#guard",
        "#synth",
        "#exit",
    }
)

_SCOPED_IN_STARTERS = frozenset(
    {
        "set_option",
        "open",
        "attribute",
        "universe",
        "universes",
        "variable",
        "local",
        "scoped",
        "include",
        "omit",
    }
)

_FIRST_TOKEN_RE = re.compile(r"^(@\[|#[A-Za-z_][A-Za-z0-9_]*|[A-Za-z_][A-Za-z0-9_']*)")
_MODIFIER_RE = re.compile(
    r"^(?:private|protected|noncomputable|partial|unsafe|scoped|local)\s+"
)
_DECL_NAME_RE = re.compile(
    r"^(def|theorem|lemma|abbrev|opaque|axiom|instance|structure|class|"
    r"inductive|coinductive|namespace|section|end)\s+([A-Za-z_«][A-Za-z0-9_.'»]*)"
)
_MIMALLOC_STATS_RE = re.compile(r"(?:heap stats:|reserved:|committed:|mimalloc)", re.IGNORECASE)
_IN_END_RE = re.compile(r"(?:^|\s)in\s*$")
_EXIT_RE = re.compile(r"^\s*#exit\b")


@dataclass(frozen=True)
class LeanCommand:
    index: int
    kind: str
    name: str
    start_line: int
    end_line: int
    text: str
    open_scopes_after: tuple[tuple[str, str | None], ...]


def _first_token_col0(stripped_line: str) -> str | None:
    if not stripped_line or stripped_line[0].isspace():
        return None
    m = _FIRST_TOKEN_RE.match(stripped_line)
    return m.group(1) if m else None


def _is_command_start_line(stripped_line: str) -> bool:
    tok = _first_token_col0(stripped_line)
    if tok is None:
        return False
    if tok == "@[":
        return True
    return tok in _CMD_STARTERS


def _update_delim_depth(stripped_line: str, depth: int, lineno: int) -> int:
    for ch in stripped_line:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth < 0:
                raise UnsupportedSyntaxError(f"unmatched closing delimiter {ch!r} at line {lineno}")
    return depth


def _strip_leading_attrs_and_in(stripped_text: str) -> str:
    s = stripped_text.strip()
    while True:
        # Remove leading @[...]
        if s.startswith("@["):
            depth = 0
            end_idx = -1
            for i, ch in enumerate(s[1:], start=1):
                if ch == "[":
                    depth += 1
                elif ch == "]":
                    depth -= 1
                    if depth == 0:
                        end_idx = i
                        break
            if end_idx == -1:
                break
            s = s[end_idx + 1 :].lstrip()
            continue
        # Remove leading `set_option ... in ` / `open ... in ` prefix.
        m_tok = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\b", s)
        if m_tok and m_tok.group(1) in _SCOPED_IN_STARTERS:
            # Find standalone `in` followed by whitespace and another command starter.
            found = False
            for m_in in re.finditer(r"\bin\b\s+", s):
                rest = s[m_in.end() :]
                m_next = _FIRST_TOKEN_RE.match(rest)
                if m_next and (m_next.group(1) == "@[" or m_next.group(1) in _CMD_STARTERS):
                    s = rest
                    found = True
                    break
            if found:
                continue
        m_mod = _MODIFIER_RE.match(s)
        if m_mod:
            s = s[m_mod.end() :].lstrip()
            continue
        break
    return s


def _classify_command(stripped_text: str, start_line: int) -> tuple[str, str]:
    core = _strip_leading_attrs_and_in(stripped_text)
    if not core:
        return ("trivia", f"<trivia@{start_line}>")
    if re.match(r"^mutual\b", core):
        inner = re.findall(
            r"\b(?:def|theorem|lemma|abbrev|inductive|coinductive)\s+([A-Za-z_«][A-Za-z0-9_.'»]*)",
            core,
        )
        label = ",".join(inner) if inner else f"mutual@{start_line}"
        return ("mutual", f"mutual({label})")
    m = _DECL_NAME_RE.match(core)
    if m:
        return (m.group(1), m.group(2))
    m_tok = _FIRST_TOKEN_RE.match(core)
    if m_tok:
        tok = m_tok.group(1)
        if tok == "example":
            return ("example", f"<example@{start_line}>")
        if tok == "section":
            return ("section", "<anonymous>")
        if tok == "end":
            return ("end", "<end>")
        if tok.startswith("#"):
            first_line = " ".join(core.splitlines()[0].split())
            return (tok, first_line[:80])
        return (tok, f"<{tok}@{start_line}>")
    return ("command", f"<command@{start_line}>")


def _ends_with_scoped_in(stripped_lines: Sequence[str]) -> bool:
    non_empty = [ln.strip() for ln in stripped_lines if ln.strip()]
    if not non_empty:
        return False
    last = non_empty[-1]
    if not _IN_END_RE.search(last):
        return False
    # Check the last command line (ignoring earlier attribute lines) starts with a scoped-in keyword.
    for ln in reversed(non_empty):
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\b", ln)
        if m and m.group(1) in _SCOPED_IN_STARTERS:
            return True
        if ln.startswith("@["):
            continue
        if _IN_END_RE.search(ln):
            continue
        break
    return False


def _ends_with_bare_attr(stripped_lines: Sequence[str]) -> bool:
    non_empty = [ln.strip() for ln in stripped_lines if ln.strip()]
    if not non_empty:
        return False
    return non_empty[-1].startswith("@[") and non_empty[-1].endswith("]")


def _apply_scope_transition(
    stack: list[tuple[str, str | None]],
    kind: str,
    stripped_core: str,
    lineno: int,
) -> None:
    if kind == "namespace":
        m = re.match(r"^namespace\s+([A-Za-z_«][A-Za-z0-9_.'»]*)\s*$", stripped_core)
        if not m:
            raise UnsupportedSyntaxError(f"unsupported namespace syntax at line {lineno}")
        for seg in m.group(1).split("."):
            stack.append(("namespace", seg))
    elif kind == "section":
        m = re.match(r"^section(?:\s+([A-Za-z_«][A-Za-z0-9_.'»]*))?\s*$", stripped_core)
        if not m:
            raise UnsupportedSyntaxError(f"unsupported section syntax at line {lineno}")
        name = m.group(1)
        if name:
            for seg in name.split("."):
                stack.append(("section", seg))
        else:
            stack.append(("section", None))
    elif kind == "end":
        m = re.match(r"^end(?:\s+([A-Za-z_«][A-Za-z0-9_.'»]*))?\s*$", stripped_core)
        if not m:
            raise UnsupportedSyntaxError(f"unsupported end syntax at line {lineno}")
        target = m.group(1)
        if not target:
            if not stack:
                raise UnsupportedSyntaxError(f"unmatched 'end' at line {lineno}")
            stack.pop()
            return
        segs = list(reversed(target.split(".")))
        for seg in segs:
            if not stack:
                raise UnsupportedSyntaxError(f"unmatched 'end {target}' at line {lineno}")
            _, top_name = stack.pop()
            if top_name != seg:
                raise UnsupportedSyntaxError(
                    f"mismatched 'end {target}' at line {lineno} (expected {top_name!r}, got {seg!r})"
                )


def split_lean_commands(source: str) -> list[LeanCommand]:
    """Split Lean 4 source into declaration/command units preserving scopes.

    Handles `--` comments, nested `/- ... -/` comments, strings, `set_option ... in`
    (and other `... in` scoped modifiers), attributes, `mutual ... end`, and nested
    `namespace`/`section` blocks. Raises UnsupportedSyntaxError on malformed or
    unsupported syntax.
    """
    norm = source.replace("\r\n", "\n")
    try:
        stripped = strip_lean_comments_and_strings(norm, strict=True)
    except LeanLexError as exc:
        raise UnsupportedSyntaxError(str(exc)) from exc

    orig_lines = norm.split("\n")
    if orig_lines and orig_lines[-1] == "":
        orig_lines = orig_lines[:-1]
    stripped_lines = stripped.split("\n")[: len(orig_lines)]

    raw_chunks: list[tuple[int, int, list[str], list[str]]] = []
    cur_orig: list[str] = []
    cur_strip: list[str] = []
    cur_start = 1
    leading_orig: list[str] = []
    leading_strip: list[str] = []
    leading_start: int | None = None

    delim_depth = 0
    mutual_depth = 0
    in_block_doc = False

    def _flush(end_line: int) -> None:
        nonlocal cur_orig, cur_strip
        if cur_orig:
            raw_chunks.append((cur_start, end_line, cur_orig, cur_strip))
            cur_orig = []
            cur_strip = []

    for idx, (oline, sline) in enumerate(zip(orig_lines, stripped_lines)):
        lineno = idx + 1
        if _EXIT_RE.match(sline):
            raise UnsupportedSyntaxError(f"#exit is unsupported at line {lineno}")

        s_trim = sline.strip()
        o_trim = oline.strip()

        if delim_depth == 0 and mutual_depth == 0 and not s_trim:
            # Blank or pure-comment line. Attach docstrings/comments that precede a new
            # command to `leading_*` once we see a blank line or `/--` doc start.
            starts_doc = o_trim.startswith("/--") or o_trim.startswith("/-!")
            if starts_doc:
                in_block_doc = "-/" not in o_trim[3:]
            elif in_block_doc and "-/" in o_trim:
                in_block_doc = False

            if not cur_orig:
                if leading_start is None:
                    leading_start = lineno
                leading_orig.append(oline)
                leading_strip.append(sline)
            else:
                if not leading_orig:
                    leading_start = lineno
                leading_orig.append(oline)
                leading_strip.append(sline)
            continue

        is_start = delim_depth == 0 and _is_command_start_line(sline)
        tok0 = _first_token_col0(sline) if delim_depth == 0 else None

        if mutual_depth > 0:
            if leading_orig:
                cur_orig.extend(leading_orig)
                cur_strip.extend(leading_strip)
                leading_orig = []
                leading_strip = []
                leading_start = None
            cur_orig.append(oline)
            cur_strip.append(sline)
            if tok0 == "mutual":
                mutual_depth += 1
            elif tok0 == "end":
                mutual_depth -= 1
            delim_depth = _update_delim_depth(sline, delim_depth, lineno)
            continue

        if is_start:
            # Attach to current command if current ends with `... in` or bare `@[...]`.
            if cur_orig and (_ends_with_scoped_in(cur_strip) or _ends_with_bare_attr(cur_strip)):
                if leading_orig:
                    cur_orig.extend(leading_orig)
                    cur_strip.extend(leading_strip)
                    leading_orig = []
                    leading_strip = []
                    leading_start = None
                cur_orig.append(oline)
                cur_strip.append(sline)
                if tok0 == "mutual":
                    mutual_depth += 1
                delim_depth = _update_delim_depth(sline, delim_depth, lineno)
                continue

            if cur_orig:
                prev_end = (leading_start - 1) if leading_start is not None else (lineno - 1)
                _flush(prev_end)

            if leading_orig:
                cur_start = leading_start if leading_start is not None else lineno
                cur_orig = list(leading_orig)
                cur_strip = list(leading_strip)
                leading_orig = []
                leading_strip = []
                leading_start = None
            else:
                cur_start = lineno
                cur_orig = []
                cur_strip = []

            cur_orig.append(oline)
            cur_strip.append(sline)
            if tok0 == "mutual":
                mutual_depth += 1
            delim_depth = _update_delim_depth(sline, delim_depth, lineno)
            continue

        # Continuation line.
        if not cur_orig:
            raise UnsupportedSyntaxError(f"unexpected top-level syntax at line {lineno}: {o_trim[:60]!r}")
        if leading_orig:
            cur_orig.extend(leading_orig)
            cur_strip.extend(leading_strip)
            leading_orig = []
            leading_strip = []
            leading_start = None
        cur_orig.append(oline)
        cur_strip.append(sline)
        delim_depth = _update_delim_depth(sline, delim_depth, lineno)

    if leading_orig:
        if cur_orig:
            cur_orig.extend(leading_orig)
            cur_strip.extend(leading_strip)
        else:
            raw_chunks.append((leading_start or 1, len(orig_lines), leading_orig, leading_strip))
    if cur_orig:
        _flush(len(orig_lines))

    if delim_depth != 0:
        raise UnsupportedSyntaxError(f"unclosed delimiter(s) at end of file (depth={delim_depth})")
    if mutual_depth != 0:
        raise UnsupportedSyntaxError("unclosed 'mutual' block at end of file")

    # Group contiguous leading import/prelude lines as command 0.
    commands: list[LeanCommand] = []
    scope_stack: list[tuple[str, str | None]] = []
    import_orig: list[str] = []
    import_start: int | None = None
    import_end: int | None = None
    seen_non_import = False

    def _emit_imports() -> None:
        nonlocal import_orig, import_start, import_end
        if import_orig and import_start is not None and import_end is not None:
            commands.append(
                LeanCommand(
                    index=len(commands),
                    kind="imports",
                    name="<imports>",
                    start_line=import_start,
                    end_line=import_end,
                    text="\n".join(import_orig).strip("\n"),
                    open_scopes_after=tuple(scope_stack),
                )
            )
            import_orig = []
            import_start = None
            import_end = None

    for start_line, end_line, o_lines, s_lines in raw_chunks:
        s_joined = "\n".join(s_lines)
        if _ends_with_scoped_in(s_lines):
            raise UnsupportedSyntaxError(f"dangling '... in' modifier with no target command at line {start_line}")
        if _ends_with_bare_attr(s_lines):
            raise UnsupportedSyntaxError(f"dangling attribute with no target command at line {start_line}")
        kind, name = _classify_command(s_joined, start_line)
        if kind == "trivia":
            continue
        if kind in ("import", "prelude"):
            if seen_non_import:
                raise UnsupportedSyntaxError(f"'{kind}' after non-import command at line {start_line}")
            if import_start is None:
                import_start = start_line
            import_end = end_line
            import_orig.extend(o_lines)
            continue

        _emit_imports()
        seen_non_import = True
        core = _strip_leading_attrs_and_in(s_joined)
        if kind in ("namespace", "section", "end"):
            _apply_scope_transition(scope_stack, kind, core, start_line)

        # Trim trailing pure blank lines from chunk display text while preserving accurate end_line.
        trimmed_o = list(o_lines)
        trimmed_s = list(s_lines)
        adj_end = end_line
        while trimmed_o and not trimmed_s[-1].strip() and not trimmed_o[-1].strip():
            trimmed_o.pop()
            trimmed_s.pop()
            adj_end -= 1
        adj_start = start_line
        while trimmed_o and not trimmed_s[0].strip() and not trimmed_o[0].strip():
            trimmed_o.pop(0)
            trimmed_s.pop(0)
            adj_start += 1

        commands.append(
            LeanCommand(
                index=len(commands),
                kind=kind,
                name=name,
                start_line=adj_start,
                end_line=max(adj_start, adj_end),
                text="\n".join(trimmed_o),
                open_scopes_after=tuple(scope_stack),
            )
        )

    _emit_imports()
    return commands


def render_prefix(commands: Sequence[LeanCommand], up_to_index: int) -> str:
    """Render commands[0..up_to_index] inclusive, closing any still-open scopes."""
    if not commands:
        return ""
    if up_to_index < 0 or up_to_index >= len(commands):
        raise IndexError(f"up_to_index {up_to_index} out of range for {len(commands)} commands")
    parts = [cmd.text for cmd in commands[: up_to_index + 1]]
    closing: list[str] = []
    for _, scope_name in reversed(commands[up_to_index].open_scopes_after):
        closing.append(f"end {scope_name}" if scope_name else "end")
    if closing:
        parts.append("\n".join(closing))
    return "\n\n".join(parts) + "\n"


def _build_env_and_flags(
    *,
    disable_async: bool = False,
    mimalloc_show_stats: bool = False,
    mimalloc_purge_delay: int | None = None,
    max_memory_mib: int | None = None,
) -> tuple[list[str], dict[str, str], dict[str, Any]]:
    extra_args: list[str] = []
    env: dict[str, str] = {}
    if disable_async:
        extra_args.append("-DElab.async=false")
    if max_memory_mib is not None:
        extra_args.extend(["-M", str(max_memory_mib)])
    if mimalloc_show_stats:
        env["MIMALLOC_SHOW_STATS"] = "1"
    if mimalloc_purge_delay is not None:
        env["MIMALLOC_PURGE_DELAY"] = str(mimalloc_purge_delay)
    meta = {
        "threads": 1,
        "disable_async": disable_async,
        "async_note": (
            "-j1 does NOT disable asynchronous elaboration; "
            + ("-DElab.async=false was explicitly passed." if disable_async else "default async elaboration kept.")
        ),
        "mimalloc_show_stats": mimalloc_show_stats,
        "mimalloc_purge_delay": mimalloc_purge_delay,
        "max_memory_mib": max_memory_mib,
    }
    return extra_args, env, meta


def profile_prefixes(
    source_path: Path,
    out_dir: Path,
    lean: str | None = None,
    *,
    binary_search: bool = False,
    threshold_mib: float | None = None,
    disable_async: bool = False,
    mimalloc_show_stats: bool = False,
    mimalloc_purge_delay: int | None = None,
    timeout: float | None = None,
    max_memory_mib: int | None = None,
    extra_lean_args: Sequence[str] = (),
    lean_path_env: str | None = None,
    measure_fn: Callable[[int, Path, Path, list[str], dict[str, str]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run progressive declaration-prefix checks and optional binary search."""
    source = source_path.read_text(encoding="utf-8")
    commands = split_lean_commands(source)
    out_dir.mkdir(parents=True, exist_ok=True)

    exe = lean or shutil.which("lean")
    if measure_fn is None and not exe:
        raise FileNotFoundError("Lean executable not found on PATH")

    extra_args, env, factor_meta = _build_env_and_flags(
        disable_async=disable_async,
        mimalloc_show_stats=mimalloc_show_stats,
        mimalloc_purge_delay=mimalloc_purge_delay,
        max_memory_mib=max_memory_mib,
    )
    extra_args = [*extra_lean_args, *extra_args]
    if lean_path_env is not None:
        env["LEAN_PATH"] = lean_path_env

    cache: dict[int, dict[str, Any]] = {}
    mimalloc_detected_any = False

    def _eval_index(k: int) -> dict[str, Any]:
        nonlocal mimalloc_detected_any
        if k in cache:
            return cache[k]
        cmd = commands[k]
        step_dir = out_dir / f"prefix_{k:03d}"
        step_dir.mkdir(parents=True, exist_ok=True)
        prefix_src = render_prefix(commands, k)
        src_file = step_dir / "Prefix.lean"
        olean_file = step_dir / "Prefix.olean"
        log_file = step_dir / "Prefix.log"
        src_file.write_text(prefix_src, encoding="utf-8", newline="\n")

        if measure_fn is not None:
            raw = measure_fn(k, src_file, log_file, list(extra_args), dict(env))
            log_text = log_file.read_text(encoding="utf-8", errors="replace") if log_file.is_file() else str(raw.get("log_text", ""))
        else:
            assert exe is not None
            raw = runner.run_command_measured(
                [exe, "-j1", *extra_args, "-o", olean_file.name, src_file.name],
                cwd=step_dir,
                log_path=log_file,
                out_dir=out_dir,
                timeout=timeout,
                env=env,
                phase="compile",
                artifact_paths={"source": src_file, "olean": olean_file},
            )
            log_text = log_file.read_text(encoding="utf-8", errors="replace") if log_file.is_file() else ""

        mimalloc_seen = bool(_MIMALLOC_STATS_RE.search(log_text)) if mimalloc_show_stats else None
        if mimalloc_seen:
            mimalloc_detected_any = True

        sg = audit.check_source_guards(prefix_src)
        peak = raw.get("peak_mib")
        peak_val = float(peak) if isinstance(peak, (int, float)) and not isinstance(peak, bool) and float(peak) > 0 else None
        rec = {
            "index": k,
            "kind": cmd.kind,
            "name": cmd.name,
            "start_line": cmd.start_line,
            "end_line": cmd.end_line,
            "closed_scopes": [s[1] or "<anonymous>" for s in reversed(cmd.open_scopes_after)],
            "ok": bool(raw.get("ok", False)),
            "status": str(raw.get("status", "ok" if raw.get("ok") else "unknown_termination")),
            "phase": str(raw.get("phase", "compile")),
            "peak_mib": peak_val,
            "seconds": raw.get("seconds"),
            "peak_delta_mib": None,
            "source_guard_ok": sg["ok"],
            "mimalloc_stats_detected": mimalloc_seen,
            "log": schema.sanitize_relpath(log_file, out_dir),
            "source": schema.sanitize_relpath(src_file, out_dir),
        }
        cache[k] = rec
        return rec

    steps: list[dict[str, Any]] = []
    if binary_search and commands:
        # Evaluate endpoints first, then bisect the first failing or over-threshold command.
        lo, hi = 0, len(commands) - 1
        _eval_index(lo)
        _eval_index(hi)

        def _is_bad(rec: Mapping[str, Any]) -> bool:
            if not rec["ok"]:
                return True
            if threshold_mib is not None and rec["peak_mib"] is not None:
                return float(rec["peak_mib"]) > threshold_mib
            return False

        if _is_bad(cache[hi]) and not _is_bad(cache[lo]):
            while lo + 1 < hi:
                mid = (lo + hi) // 2
                if _is_bad(_eval_index(mid)):
                    hi = mid
                else:
                    lo = mid
            transition_index: int | None = hi
        elif _is_bad(cache[lo]):
            transition_index = lo
        else:
            transition_index = None
        steps = [cache[k] for k in sorted(cache)]
    else:
        transition_index = None
        for k in range(len(commands)):
            steps.append(_eval_index(k))

    # Compute deltas between consecutive evaluated steps without assuming monotonicity.
    prev_peak: float | None = None
    prev_idx: int | None = None
    heaviest_step: dict[str, Any] | None = None
    max_peak_step: dict[str, Any] | None = None
    first_failure: dict[str, Any] | None = None
    non_monotonic_drops = 0

    for rec in steps:
        cur_peak = rec["peak_mib"]
        if cur_peak is not None and prev_peak is not None and prev_idx == rec["index"] - 1:
            delta = round(cur_peak - prev_peak, 2)
            rec["peak_delta_mib"] = delta
            if delta < 0:
                non_monotonic_drops += 1
            if heaviest_step is None or delta > float(heaviest_step["peak_delta_mib"]):
                heaviest_step = {
                    "index": rec["index"],
                    "name": rec["name"],
                    "start_line": rec["start_line"],
                    "end_line": rec["end_line"],
                    "peak_mib": cur_peak,
                    "peak_delta_mib": delta,
                }
        if cur_peak is not None:
            if max_peak_step is None or cur_peak > float(max_peak_step["peak_mib"]):
                max_peak_step = {
                    "index": rec["index"],
                    "name": rec["name"],
                    "start_line": rec["start_line"],
                    "end_line": rec["end_line"],
                    "peak_mib": cur_peak,
                }
        if not rec["ok"] and first_failure is None:
            first_failure = {
                "index": rec["index"],
                "name": rec["name"],
                "start_line": rec["start_line"],
                "end_line": rec["end_line"],
                "status": rec["status"],
                "phase": rec["phase"],
            }
        prev_peak = cur_peak
        prev_idx = rec["index"]

    if mimalloc_show_stats:
        factor_meta["mimalloc_stats_detected"] = mimalloc_detected_any
        factor_meta["allocator_flag_effective"] = mimalloc_detected_any
        if not mimalloc_detected_any:
            factor_meta["allocator_note"] = (
                "MIMALLOC_SHOW_STATS=1 was set, but no mimalloc stats output was observed; "
                "do not assume MIMALLOC_PURGE_DELAY is effective on this build."
            )
    elif mimalloc_purge_delay is not None:
        factor_meta["allocator_flag_effective"] = None
        factor_meta["allocator_note"] = (
            "MIMALLOC_PURGE_DELAY was set without MIMALLOC_SHOW_STATS=1 verification."
        )

    report = {
        "schema_version": schema.SCHEMA_VERSION,
        "module": source_path.name,
        "source_digest": schema.sha256_text(source),
        "mode": "binary_search" if binary_search else "progressive",
        "command_count": len(commands),
        "evaluated_count": len(steps),
        "threshold_mib": threshold_mib,
        "transition_index": transition_index,
        "non_monotonic_drops": non_monotonic_drops,
        "factors": factor_meta,
        "heaviest_step": heaviest_step,
        "max_peak_step": max_peak_step,
        "first_failure": first_failure,
        "steps": steps,
        "caveat": (
            "Prefix peak delta measures full fresh-process recompilation of prefix 0..k "
            "minus prefix 0..(k-1), NOT isolated true allocation of declaration k alone. "
            "Peak memory is NOT assumed monotonic; negative deltas are preserved."
        ),
    }
    schema.write_json_atomic(out_dir / "profile_report.json", report)
    return report


def compare_single_factor(
    source_path: Path,
    out_dir: Path,
    lean: str | None = None,
    *,
    factor: str,
    value: Any = True,
    timeout: float | None = None,
    max_memory_mib: int | None = None,
    measure_fn: Callable[[int, Path, Path, list[str], dict[str, str]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compare baseline progressive profile against one isolated factor change."""
    valid = {"disable_async", "mimalloc_show_stats", "mimalloc_purge_delay"}
    if factor not in valid:
        raise ValueError(f"factor must be one of {sorted(valid)}, got {factor!r}")
    base = profile_prefixes(
        source_path, out_dir / "baseline", lean, timeout=timeout, max_memory_mib=max_memory_mib, measure_fn=measure_fn
    )
    cand_kwargs: dict[str, Any] = {factor: value}
    cand = profile_prefixes(
        source_path,
        out_dir / f"variant_{factor}",
        lean,
        timeout=timeout,
        max_memory_mib=max_memory_mib,
        measure_fn=measure_fn,
        **cand_kwargs,
    )
    base_max = (base.get("max_peak_step") or {}).get("peak_mib")
    cand_max = (cand.get("max_peak_step") or {}).get("peak_mib")
    delta_max = round(cand_max - base_max, 2) if (base_max is not None and cand_max is not None) else None
    result = {
        "schema_version": schema.SCHEMA_VERSION,
        "factor": factor,
        "value": value,
        "baseline_max_peak_mib": base_max,
        "variant_max_peak_mib": cand_max,
        "delta_max_peak_mib": delta_max,
        "baseline_first_failure": base.get("first_failure"),
        "variant_first_failure": cand.get("first_failure"),
        "baseline_factors": base.get("factors"),
        "variant_factors": cand.get("factors"),
    }
    schema.write_json_atomic(out_dir / "factor_compare.json", result)
    return result


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--lean", default=None)
    parser.add_argument("--binary-search", action="store_true")
    parser.add_argument("--threshold-mib", type=float, default=None)
    parser.add_argument("--disable-async", action="store_true")
    parser.add_argument("--mimalloc-show-stats", action="store_true")
    parser.add_argument("--mimalloc-purge-delay", type=int, default=None)
    parser.add_argument("--timeout", type=float, default=None)
    parser.add_argument("--max-memory", type=int, default=None)
    parser.add_argument("--split-only", action="store_true")
    args = parser.parse_args(argv)

    try:
        if args.split_only:
            cmds = split_lean_commands(args.source.read_text(encoding="utf-8"))
            print(
                json.dumps(
                    [
                        {
                            "index": c.index,
                            "kind": c.kind,
                            "name": c.name,
                            "start_line": c.start_line,
                            "end_line": c.end_line,
                            "open_scopes_after": list(c.open_scopes_after),
                        }
                        for c in cmds
                    ],
                    indent=2,
                )
            )
            return 0
        report = profile_prefixes(
            args.source,
            args.out,
            args.lean,
            binary_search=args.binary_search,
            threshold_mib=args.threshold_mib,
            disable_async=args.disable_async,
            mimalloc_show_stats=args.mimalloc_show_stats,
            mimalloc_purge_delay=args.mimalloc_purge_delay,
            timeout=args.timeout,
            max_memory_mib=args.max_memory,
        )
    except (UnsupportedSyntaxError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        return 2

    print(json.dumps(report, indent=2))
    return 0 if report["first_failure"] is None else 1


if __name__ == "__main__":
    raise SystemExit(main())
