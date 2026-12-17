"""Lean comment/string stripper shared by audit (#2) and profile (#10)."""

from __future__ import annotations


class LeanLexError(ValueError):
    """Raised when a Lean source contains malformed comments or literals."""


def strip_lean_comments_and_strings(source: str, *, strict: bool = True) -> str:
    """Replace Lean comments, string/char literals, and guillemets with spaces.

    Newlines are preserved 1-to-1 so line and column numbers stay intact.
    Supports nested `/- ... -/` block comments (including `/--` and `/-!`),
    `--` line comments, escaped string literals, and `«...»` identifiers.
    """
    n = len(source)
    out: list[str] = []
    i = 0
    line = 1
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""

        # Line comment: `--` to end of line.
        if ch == "-" and nxt == "-":
            while i < n and source[i] != "\n":
                out.append(" ")
                i += 1
            continue

        # Nested block comment: `/- ... -/`.
        if ch == "/" and nxt == "-":
            depth = 1
            start_line = line
            out.append(" ")
            out.append(" ")
            i += 2
            while i < n and depth > 0:
                c = source[i]
                c2 = source[i + 1] if i + 1 < n else ""
                if c == "/" and c2 == "-":
                    depth += 1
                    out.append(" ")
                    out.append(" ")
                    i += 2
                elif c == "-" and c2 == "/":
                    depth -= 1
                    out.append(" ")
                    out.append(" ")
                    i += 2
                else:
                    if c == "\n":
                        out.append("\n")
                        line += 1
                    else:
                        out.append(" ")
                    i += 1
            if depth > 0 and strict:
                raise LeanLexError(f"unclosed block comment starting at line {start_line}")
            continue

        # Double-quoted string literal.
        if ch == '"':
            start_line = line
            out.append(" ")
            i += 1
            closed = False
            while i < n:
                c = source[i]
                if c == "\\" and i + 1 < n:
                    out.append(" ")
                    if source[i + 1] == "\n":
                        out.append("\n")
                        line += 1
                    else:
                        out.append(" ")
                    i += 2
                elif c == '"':
                    out.append(" ")
                    i += 1
                    closed = True
                    break
                else:
                    if c == "\n":
                        out.append("\n")
                        line += 1
                    else:
                        out.append(" ")
                    i += 1
            if not closed and strict:
                raise LeanLexError(f"unclosed string literal starting at line {start_line}")
            continue

        # Guillemet-escaped identifier `«...»`.
        if ch == "«":
            start_line = line
            out.append("«")
            i += 1
            closed = False
            while i < n:
                c = source[i]
                if c == "»":
                    out.append("»")
                    i += 1
                    closed = True
                    break
                if c == "\n":
                    out.append("\n")
                    line += 1
                else:
                    out.append(c)
                i += 1
            if not closed and strict:
                raise LeanLexError(f"unclosed escaped identifier starting at line {start_line}")
            continue

        # Character literal `'a'` or `'\n'` (avoid prime suffix on identifiers like `x'`).
        if ch == "'":
            prev = source[i - 1] if i > 0 else ""
            is_ident_prev = prev.isalnum() or prev in ("_", "'", "»")
            if not is_ident_prev:
                if nxt == "\\" and i + 3 < n and source[i + 3] == "'":
                    out.extend("    ")
                    i += 4
                    continue
                if nxt and nxt not in ("'", "\n") and i + 2 < n and source[i + 2] == "'":
                    out.extend("   ")
                    i += 3
                    continue

        if ch == "\n":
            line += 1
        out.append(ch)
        i += 1

    return "".join(out)
