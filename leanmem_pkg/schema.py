"""Shared schema, digest, path-sanitization, and report helpers (#3)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import statistics
import tempfile
from typing import Any, Mapping, Sequence

SCHEMA_VERSION = "2.0.0"
LEGACY_SCHEMA_VERSION = "1.0-legacy"

_ABS_HOST_PATH_RE = re.compile(
    r"(?:(?:^|[\s\"'(=])[A-Za-z]:[\\/]"
    r"|(?:^|[\s\"'(=])\\\\[A-Za-z0-9_.-]"
    r"|(?:^|[\s\"'(=])/(?:home|Users|root|tmp|var|opt|etc|usr|mnt|srv|proc|sys)(?:/|$))"
)

_LOCAL_ONLY_KEYS = frozenset({"storage_location", "local_root", "host_path", "raw_argv0"})


def sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return "sha256:" + h.hexdigest()


def sanitize_relpath(path: Path, base: Path) -> str:
    """Return a POSIX relative path under base, or basename if outside base."""
    try:
        rel = path.resolve().relative_to(base.resolve())
        return rel.as_posix()
    except ValueError:
        return path.name


def sanitize_command(cmd: Sequence[str], base: Path | None = None) -> list[str]:
    """Strip host directory prefixes from an argv list for shareable logs."""
    out: list[str] = []
    for idx, arg in enumerate(cmd):
        if idx == 0:
            out.append(Path(arg).name or arg)
            continue
        if _ABS_HOST_PATH_RE.search(arg):
            p = Path(arg)
            if base is not None:
                out.append(sanitize_relpath(p, base))
            else:
                out.append(p.name or arg)
        else:
            out.append(arg.replace("\\", "/"))
    return out


def has_absolute_host_path(obj: Any) -> bool:
    """Return True if any string value in obj appears to contain a host path."""
    if isinstance(obj, str):
        return bool(_ABS_HOST_PATH_RE.search(obj))
    if isinstance(obj, Mapping):
        return any(has_absolute_host_path(k) or has_absolute_host_path(v) for k, v in obj.items())
    if isinstance(obj, (list, tuple, set)):
        return any(has_absolute_host_path(item) for item in obj)
    return False


def find_absolute_host_paths(obj: Any, prefix: str = "") -> list[tuple[str, str]]:
    """Return (json_path, value) pairs matching host absolute path patterns."""
    hits: list[tuple[str, str]] = []
    if isinstance(obj, str):
        if _ABS_HOST_PATH_RE.search(obj):
            hits.append((prefix or "$", obj))
    elif isinstance(obj, Mapping):
        for k, v in obj.items():
            key_path = f"{prefix}.{k}" if prefix else str(k)
            hits.extend(find_absolute_host_paths(k, f"{key_path}<key>"))
            hits.extend(find_absolute_host_paths(v, key_path))
    elif isinstance(obj, (list, tuple)):
        for i, item in enumerate(obj):
            hits.extend(find_absolute_host_paths(item, f"{prefix}[{i}]"))
    return hits


def empty_memory_record() -> dict[str, Any]:
    """Return a memory block where every unmeasured field is explicitly None."""
    return {
        "peak_rss_bytes": None,
        "peak_mib": None,
        "rss_sampled_bytes": None,
        "ram_anon_bytes": None,
        "ram_file_bytes": None,
        "cgroup_ram_peak_bytes": None,
        "swap_peak_bytes": None,
        "peak_source": None,
        "missing_reason": None,
        "measurement": None,
    }


def _to_optional_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    return None


def compute_medians(samples: Sequence[Mapping[str, Any]], variants: Sequence[str] | None = None) -> dict[str, float | None]:
    """Compute median peak MiB over passing samples only; None when absent."""
    names = list(variants) if variants is not None else sorted(
        {str(s["variant"]) for s in samples if "variant" in s}
    )
    medians: dict[str, float | None] = {}
    for name in names:
        vals = [
            float(s["peak_mib"])
            for s in samples
            if s.get("variant") == name
            and s.get("ok", True) is True
            and isinstance(s.get("peak_mib"), (int, float))
            and not isinstance(s.get("peak_mib"), bool)
            and float(s["peak_mib"]) > 0.0
        ]
        medians[name] = round(statistics.median(vals), 2) if vals else None
    return medians


def compute_sample_counts(samples: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    by_reason: dict[str, int] = {}
    by_variant: dict[str, dict[str, int]] = {}
    ok_count = 0
    failed_count = 0
    for s in samples:
        is_ok = bool(s.get("ok", False))
        reason = str(s.get("status") or ("ok" if is_ok else "unknown_termination"))
        variant = str(s.get("variant", "default"))
        by_reason[reason] = by_reason.get(reason, 0) + 1
        bucket = by_variant.setdefault(variant, {"total": 0, "ok": 0, "failed": 0})
        bucket["total"] += 1
        if is_ok:
            ok_count += 1
            bucket["ok"] += 1
        else:
            failed_count += 1
            bucket["failed"] += 1
    return {
        "total": len(samples),
        "ok": ok_count,
        "failed": failed_count,
        "by_reason": by_reason,
        "by_variant": by_variant,
    }


def normalize_legacy_report(data: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize a legacy v1 report.json or v2 report into the v2 schema.

    Missing metrics are kept as None (never converted to 0). Unknown fields are
    preserved under ``extra``.
    """
    if not isinstance(data, Mapping):
        raise ValueError("report root must be a JSON object")

    source_version = str(data.get("schema_version") or LEGACY_SCHEMA_VERSION)
    is_legacy = "schema_version" not in data or source_version.startswith("1.")

    known_top = {
        "schema_version",
        "source_schema_version",
        "lean",
        "toolchain",
        "platform",
        "start",
        "count",
        "chunk",
        "runs",
        "tier",
        "param_diff",
        "input_digests",
        "samples",
        "median_peak_mib",
        "counts",
        "partial_failure",
        "generated_at",
        "extra",
    }
    extra = {k: v for k, v in data.items() if k not in known_top and k not in _LOCAL_ONLY_KEYS}
    if isinstance(data.get("extra"), Mapping):
        for k, v in data["extra"].items():
            extra.setdefault(k, v)

    raw_samples = data.get("samples")
    if not isinstance(raw_samples, list):
        raw_samples = []

    norm_samples: list[dict[str, Any]] = []
    for raw in raw_samples:
        if not isinstance(raw, Mapping):
            continue
        if is_legacy:
            peak_mib = _to_optional_float(raw.get("peak_mib"))
            if peak_mib is not None and peak_mib <= 0.0:
                peak_mib = None
            mem = empty_memory_record()
            mem["peak_mib"] = peak_mib
            mem["missing_reason"] = "legacy_v1_report_no_breakdown"
            norm_samples.append(
                {
                    **{k: v for k, v in raw.items() if k not in _LOCAL_ONLY_KEYS},
                    "run": raw.get("run"),
                    "variant": raw.get("variant"),
                    "phase": raw.get("phase", "compile"),
                    "ok": bool(raw.get("ok", True)),
                    "status": raw.get("status", "ok"),
                    "returncode": raw.get("returncode", 0 if raw.get("ok", True) else None),
                    "peak_mib": peak_mib,
                    "seconds": _to_optional_float(raw.get("seconds")),
                    "memory": mem,
                    "classification": raw.get("classification"),
                    "artifacts": raw.get("artifacts", {}),
                    "audit": raw.get("audit"),
                    "command": raw.get("command"),
                    "started_at": raw.get("started_at"),
                    "finished_at": raw.get("finished_at"),
                }
            )
        else:
            sample_copy = dict(raw)
            mem_raw = raw.get("memory")
            mem = empty_memory_record()
            if isinstance(mem_raw, Mapping):
                mem.update(mem_raw)
            sample_copy["memory"] = mem
            peak_mib = _to_optional_float(sample_copy.get("peak_mib"))
            if peak_mib is not None and peak_mib <= 0.0:
                peak_mib = None
            sample_copy["peak_mib"] = peak_mib
            sample_copy["seconds"] = _to_optional_float(sample_copy.get("seconds"))
            sample_copy.setdefault("phase", "compile")
            sample_copy.setdefault("ok", sample_copy.get("status") == "ok")
            sample_copy.setdefault("status", "ok" if sample_copy["ok"] else "unknown_termination")
            norm_samples.append(sample_copy)

    variants = list(data.get("median_peak_mib", {}).keys()) if isinstance(data.get("median_peak_mib"), Mapping) else None
    counts = compute_sample_counts(norm_samples)
    medians = compute_medians(norm_samples, variants=variants)

    normalized: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "source_schema_version": source_version,
        "lean": data.get("lean"),
        "toolchain": data.get("toolchain"),
        "platform": data.get("platform"),
        "start": data.get("start"),
        "count": data.get("count"),
        "chunk": data.get("chunk"),
        "runs": data.get("runs") or (max((int(s["run"]) for s in norm_samples if isinstance(s.get("run"), int)), default=0)),
        "tier": data.get("tier"),
        "param_diff": dict(data["param_diff"]) if isinstance(data.get("param_diff"), Mapping) else {},
        "input_digests": dict(data["input_digests"]) if isinstance(data.get("input_digests"), Mapping) else {},
        "samples": norm_samples,
        "median_peak_mib": medians,
        "counts": counts,
        "partial_failure": counts["failed"] > 0,
        "generated_at": data.get("generated_at"),
    }
    if extra:
        normalized["extra"] = extra
    return normalized


def load_report(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    return normalize_legacy_report(json.loads(text))


def _strip_local_keys(obj: Any) -> Any:
    if isinstance(obj, Mapping):
        return {k: _strip_local_keys(v) for k, v in obj.items() if k not in _LOCAL_ONLY_KEYS}
    if isinstance(obj, list):
        return [_strip_local_keys(item) for item in obj]
    return obj


def build_shareable_summary(report: Mapping[str, Any]) -> dict[str, Any]:
    """Produce a sanitized shareable summary free of local storage pointers."""
    norm = normalize_legacy_report(report)
    summary = _strip_local_keys(norm)
    summary["shareable"] = True
    summary["contains_raw_logs"] = False
    summary["storage_separated"] = True
    return summary


def write_json_atomic(path: Path, data: Any) -> None:
    """Atomically write UTF-8 JSON so partial runs always leave readable output."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(payload)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
