"""Structured goldbach-ci job metrics analyzer with pagination dedup (#11)."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from . import schema

KNOWN_FIELDS = frozenset(
    {
        "job_id",
        "id",
        "task_id",
        "input_digest",
        "source_digest",
        "bundle_sha256",
        "tier",
        "worker",
        "worker_id",
        "host",
        "status",
        "outcome",
        "phase",
        "failure_phase",
        "failure_category",
        "failure_evidence",
        "termination_reason",
        "error_code",
        "verdict",
        "confirmed_oom",
        "confirmed_single_oom",
        "created_at",
        "started_at",
        "finished_at",
        "timestamp",
        "duration_seconds",
        "compile_seconds",
        "replay_seconds",
        "peak_mem_mb",
        "peak_ram_mb",
        "peak_swap_mb",
        "compile_peak_mem_mb",
        "compile_peak_ram_mb",
        "compile_peak_swap_mb",
        "replay_peak_mem_mb",
        "replay_peak_ram_mb",
        "replay_peak_swap_mb",
        "shadow_replay_peak_ram_mb",
        "peak_anon_mb",
        "peak_file_mb",
        "pswpin_delta",
        "pswpout_delta",
        "refault_anon_delta",
        "refault_file_delta",
        "budget_wait_ms",
        "metrics",
        "phase_metrics",
        "compile_backoff_steps",
        "replay_backoff_steps",
        "oom_killed",
        "thrash_abort",
        "lean_mem_limit",
        "cancelled",
        "timeout_phase",
        "timed_out",
        "concurrency",
        "cgroup_events",
        "memory_events_local",
        "memory_events_delta",
        "memory_stat",
        "memory_pressure_full_delta_us",
        "psi_full_delta_us",
        "cgroup_scope",
        "cgroup_reused",
        "sampling_window_seconds",
    }
)

CATEGORIES = (
    "ok",
    "in_progress",
    "kernel_oom",
    "zram_thrash_abort",
    "lean_mem_exception",
    "compile_timeout",
    "replay_timeout",
    "cancelled",
    "compile_error",
    "replay_failed",
    "unverified_oom_flag",
    "unknown",
)

VALID_DENOMINATORS = ("all_attempts", "completed", "rejected_subset")
# goldbach-ci shared/protocol.py: TERMINAL_JOB_STATUSES (job status, not phase).
_CI_TERMINAL_STATUSES = frozenset({"accepted", "rejected", "error", "cancelled"})
_OK_STATUSES = frozenset({"ok", "accepted", "passed", "succeeded", "success", "verified"})
_REPLAY_PHASES = frozenset({"replay", "replaying", "formal_replay", "shadow_replay", "leck", "shadow_leck"})
_COMPILE_PHASES = frozenset({"compile", "compiling", "dep", "compiling_deps"})
_NON_FAILURE_PHASES = frozenset({"", "completed", "queued", "pending"})
_SENSITIVE_FIELDS = frozenset({"submitter", "archive_pr_url", "callback_url", "diagnostic", "token", "email"})
_MIB = 1024 * 1024


def parse_iso_utc(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp (including trailing 'Z') on Python 3.9+."""
    if not isinstance(value, str) or not value.strip():
        return None
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _opt_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    return None


def _opt_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return int(val)
    return None


def _extract_raw_list(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [dict(x) for x in payload if isinstance(x, Mapping)]
    if isinstance(payload, Mapping):
        if isinstance(payload.get("pages"), list):
            out: list[dict[str, Any]] = []
            for page in payload["pages"]:
                out.extend(_extract_raw_list(page))
            return out
        for key in ("items", "jobs", "records", "data", "results"):
            if isinstance(payload.get(key), list):
                return [dict(x) for x in payload[key] if isinstance(x, Mapping)]
    raise ValueError("unsupported metrics payload shape; expected list or dict with items/jobs/records/pages")


def load_records_from_files(paths: Sequence[Path]) -> list[dict[str, Any]]:
    """Read raw job records from one or more JSON files (supporting paginated envelopes)."""
    rows: list[dict[str, Any]] = []
    for path in paths:
        payload = json.loads(path.read_text(encoding="utf-8"))
        rows.extend(_extract_raw_list(payload))
    return rows


def _job_snapshot(rows: list[Mapping[str, Any]]) -> Mapping[str, Any]:
    """Choose a snapshot for one job, keeping the last row on an exact tie."""
    if len(rows) == 1:
        return rows[0]

    def _time(rec: Mapping[str, Any]) -> float:
        ts = parse_iso_utc(
            rec.get("finished_at") or rec.get("started_at") or rec.get("created_at") or rec.get("timestamp")
        )
        return ts.timestamp() if ts is not None else float("-inf")

    times = [_time(row) for row in rows]
    newest = max(times)
    tied = [row for row, stamp in zip(rows, times) if stamp == newest]

    # Re-leasing a job increments attempt but preserves its first started_at.
    # Exclude only *known* earlier attempts. Older exports may omit attempt.
    def _attempt(row: Mapping[str, Any]) -> int:
        n = row.get("attempt")
        return n if type(n) is int and n >= 0 else -1

    latest_attempt = max(map(_attempt, tied))
    candidates = (row for row in reversed(tied) if _attempt(row) in (-1, latest_attempt))

    def _score(row: Mapping[str, Any]) -> tuple[bool, int]:
        status = str(row.get("status") or row.get("outcome") or "").strip().lower()
        return status in _CI_TERMINAL_STATUSES, sum(v is not None for v in row.values())

    return max(candidates, key=_score)


def deduplicate_by_job_id(records: Sequence[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], int, int]:
    """Deduplicate records across paginated responses using `job_id` (or `id`).

    Keep the latest timestamp per job. For equal or absent timestamps prefer
    the latest known attempt, then a terminal CI status, then more non-null fields.
    Returns `(deduped, duplicates_dropped, missing_job_id_count)`.
    """
    by_id: dict[str, list[Mapping[str, Any]]] = {}
    no_id: list[dict[str, Any]] = []

    for rec in records:
        jid = rec.get("job_id") or rec.get("id")
        if jid is None or str(jid).strip() == "":
            no_id.append(dict(rec))
            continue
        by_id.setdefault(str(jid), []).append(rec)

    deduped = [dict(_job_snapshot(rows)) for rows in by_id.values()]
    return deduped + no_id, len(records) - len(deduped) - len(no_id), len(no_id)


def _has_cgroup_oom_evidence(rec: Mapping[str, Any]) -> bool:
    if rec.get("confirmed_oom") is True:
        return True
    for key in ("memory_events_local", "memory_events_delta", "cgroup_events"):
        ev = rec.get(key)
        if isinstance(ev, Mapping):
            for field in ("oom_kill", "oom_group_kill"):
                val = _opt_int(ev.get(field))
                if val is not None and val > 0:
                    return True
    return False


def _has_memory_pressure_evidence(rec: Mapping[str, Any]) -> bool:
    if _has_cgroup_oom_evidence(rec):
        return True
    if rec.get("thrash_abort") is True:
        return True
    psi = _opt_float(rec.get("memory_pressure_full_delta_us") or rec.get("psi_full_delta_us"))
    if psi is not None and psi > 0.0:
        return True
    swap = _opt_float(rec.get("peak_swap_mb"))
    if swap is not None and swap > 0.0:
        return True
    pswpout_top = _opt_int(rec.get("pswpout_delta"))
    if pswpout_top is not None and pswpout_top > 0:
        return True
    mstat = rec.get("memory_stat")
    if isinstance(mstat, Mapping):
        pswpout = _opt_int(mstat.get("pswpout") or mstat.get("pswpout_delta"))
        if pswpout is not None and pswpout > 0:
            return True
    return False


def _extract_failure_phase(rec: Mapping[str, Any]) -> str | None:
    raw = rec.get("failure_phase")
    if raw is not None and str(raw).strip():
        return str(raw).strip()
    phase = rec.get("phase")
    if phase is not None:
        cleaned = str(phase).strip()
        if cleaned.lower() not in _NON_FAILURE_PHASES:
            return cleaned
    return None


def classify_record(rec: Mapping[str, Any]) -> tuple[str, bool, list[str]]:
    """Classify a structured CI job record without conflating `oom_killed` with kernel OOM.

    Returns `(category, needs_verification, notes)`.
    """
    notes: list[str] = []
    status = str(rec.get("status") or rec.get("outcome") or "").strip().lower()
    reason = str(rec.get("termination_reason") or rec.get("failure_category") or "").strip().lower()
    error_code = str(rec.get("error_code") or "").strip().lower()
    phase_val = _extract_failure_phase(rec)
    phase = phase_val.lower() if phase_val is not None else ""
    timeout_phase = str(rec.get("timeout_phase") or "").strip().lower()

    if rec.get("cancelled") is True or status == "cancelled" or reason == "cancelled" or error_code == "cancelled":
        return ("cancelled", False, notes)

    # A live snapshot's phase describes current work, not its eventual outcome.
    if status in ("queued", "running", "pending"):
        return ("in_progress", False, notes)

    if rec.get("thrash_abort") is True or reason in ("thrash_abort", "zram_thrash_abort"):
        return ("zram_thrash_abort", False, notes)

    if _has_cgroup_oom_evidence(rec):
        return ("kernel_oom", False, notes)

    if rec.get("lean_mem_limit") is True or reason in ("lean_mem_limit", "lean_mem_exception"):
        return ("lean_mem_exception", False, notes)

    if reason == "replay_timeout" or error_code == "replay_timeout" or timeout_phase in _REPLAY_PHASES or (
        (rec.get("timed_out") is True or status == "timeout" or reason == "wall_timeout")
        and phase in _REPLAY_PHASES
    ):
        if not _has_memory_pressure_evidence(rec):
            notes.append("replay_timeout_without_memory_pressure_evidence")
        return ("replay_timeout", False, notes)

    if (
        reason == "compile_timeout"
        or error_code in ("compile_timeout", "dep_compile_timeout", "statement_timeout", "precompiled_audit_timeout")
        or timeout_phase == "compile"
        or (
            (rec.get("timed_out") is True or status == "timeout" or reason == "wall_timeout")
            and (phase == "" or phase in _COMPILE_PHASES)
        )
    ):
        return ("compile_timeout", False, notes)

    if status in _OK_STATUSES and not phase and not reason and not error_code:
        return ("ok", False, notes)

    if (
        rec.get("oom_killed") is True
        or reason in ("oom", "oom_killed", "kernel_oom", "cgroup_oom")
        or error_code in ("oom_killed", "dep_compile_oom", "precompiled_audit_oom")
    ):
        notes.append("oom_killed_or_oom_label_without_cgroup_oom_kill_event_needs_verification")
        return ("unverified_oom_flag", True, notes)

    if (
        reason in ("replay_failed", "leck_failed")
        or error_code in ("verification_failed", "kernel_error", "goal_mismatch", "leck_failed", "axiom_forbidden")
        or (phase in _REPLAY_PHASES and status not in _OK_STATUSES)
    ):
        return ("replay_failed", False, notes)

    if (
        reason in ("compile_error", "type_error", "heartbeat_exhausted")
        or error_code in (
            "compile_error",
            "dep_compile_error",
            "unknown_theorem",
            "statement_type_error",
            "statement_import_error",
            "precompiled_policy_violation",
        )
        or (phase in _COMPILE_PHASES and status not in _OK_STATUSES)
    ):
        return ("compile_error", False, notes)

    if status in _OK_STATUSES:
        return ("ok", False, notes)

    notes.append("insufficient_structured_evidence")
    return ("unknown", True, notes)


def _normalize_record(rec: Mapping[str, Any]) -> dict[str, Any]:
    nested_metrics = rec.get("metrics")
    if isinstance(nested_metrics, Mapping):
        src: dict[str, Any] = dict(nested_metrics)
        for k, v in rec.items():
            if k != "metrics" and (k not in src or v is not None):
                src[k] = v
    else:
        src = dict(rec)

    job_id = str(src.get("job_id") or src.get("id") or "")
    task_id = str(src.get("task_id") or "unknown_task")
    digest_raw = src.get("input_digest") or src.get("source_digest") or src.get("bundle_sha256")
    digest = str(digest_raw).strip() if digest_raw is not None and str(digest_raw).strip() else None
    tier = str(src.get("tier") or "unknown_tier")
    host = str(src.get("host") or src.get("worker") or src.get("worker_id") or "unknown_host")
    status = str(src.get("status") or src.get("outcome") or "unknown").strip().lower()
    failure_phase = _extract_failure_phase(src)
    ts_raw = src.get("created_at") or src.get("started_at") or src.get("finished_at") or src.get("timestamp")
    ts_dt = parse_iso_utc(ts_raw)

    pm = src.get("phase_metrics") if isinstance(src.get("phase_metrics"), Mapping) else {}
    compile_pm = pm.get("compile") if isinstance(pm.get("compile"), Mapping) else {}
    replay_pm = pm.get("replay") if isinstance(pm.get("replay"), Mapping) else {}
    shadow_pm = pm.get("shadow_replay") if isinstance(pm.get("shadow_replay"), Mapping) else {}

    # NEVER infer missing per-phase peaks from job-level peak_ram_mb!
    compile_peak = _opt_float(src.get("compile_peak_ram_mb"))
    if compile_peak is None:
        compile_peak = _opt_float(compile_pm.get("peak_ram_mb"))
    replay_peak = _opt_float(src.get("replay_peak_ram_mb"))
    if replay_peak is None:
        replay_peak = _opt_float(replay_pm.get("peak_ram_mb"))
    shadow_peak = _opt_float(src.get("shadow_replay_peak_ram_mb"))
    if shadow_peak is None:
        shadow_peak = _opt_float(shadow_pm.get("peak_ram_mb"))

    missing_phase_peak = (compile_peak is None) or (replay_peak is None)

    mstat = src.get("memory_stat") if isinstance(src.get("memory_stat"), Mapping) else {}
    mev: Mapping[str, Any] = {}
    for ev_key in ("memory_events_local", "memory_events_delta", "cgroup_events"):
        cand = src.get(ev_key)
        if isinstance(cand, Mapping):
            mev = cand
            break
    psi_full = _opt_float(src.get("memory_pressure_full_delta_us"))
    if psi_full is None:
        psi_full = _opt_float(src.get("psi_full_delta_us"))

    anon_bytes = _opt_int(mstat.get("anon_bytes") if "anon_bytes" in mstat else mstat.get("anon"))
    if anon_bytes is None:
        peak_anon_mb = _opt_float(src.get("peak_anon_mb"))
        if peak_anon_mb is not None:
            anon_bytes = int(round(peak_anon_mb * _MIB))
    file_bytes = _opt_int(mstat.get("file_bytes") if "file_bytes" in mstat else mstat.get("file"))
    if file_bytes is None:
        peak_file_mb = _opt_float(src.get("peak_file_mb"))
        if peak_file_mb is not None:
            file_bytes = int(round(peak_file_mb * _MIB))
    pswpin = _opt_int(mstat.get("pswpin_delta") if "pswpin_delta" in mstat else mstat.get("pswpin"))
    if pswpin is None:
        pswpin = _opt_int(src.get("pswpin_delta"))
    pswpout = _opt_int(mstat.get("pswpout_delta") if "pswpout_delta" in mstat else mstat.get("pswpout"))
    if pswpout is None:
        pswpout = _opt_int(src.get("pswpout_delta"))

    telemetry_v8 = {
        "anon_bytes": anon_bytes,
        "file_bytes": file_bytes,
        "pswpin": pswpin,
        "pswpout": pswpout,
        "refault_anon_delta": _opt_int(src.get("refault_anon_delta")),
        "refault_file_delta": _opt_int(src.get("refault_file_delta")),
        "events_max": _opt_int(mev.get("max")),
        "events_oom": _opt_int(mev.get("oom")),
        "events_oom_kill": _opt_int(mev.get("oom_kill")),
        "events_oom_group_kill": _opt_int(mev.get("oom_group_kill")),
        "psi_full_delta_us": psi_full,
        "budget_wait_ms": _opt_int(src.get("budget_wait_ms")),
        "cgroup_scope": src.get("cgroup_scope"),
        "cgroup_reused": src.get("cgroup_reused"),
    }

    missing_telemetry: list[str] = []
    if compile_peak is None:
        missing_telemetry.append("compile_peak_ram_mb")
    if replay_peak is None:
        missing_telemetry.append("replay_peak_ram_mb")
    if telemetry_v8["anon_bytes"] is None:
        missing_telemetry.append("memory_stat.anon_bytes")
    if telemetry_v8["file_bytes"] is None:
        missing_telemetry.append("memory_stat.file_bytes")
    if telemetry_v8["events_oom_kill"] is None:
        missing_telemetry.append("memory_events_local.oom_kill")
    if telemetry_v8["psi_full_delta_us"] is None:
        missing_telemetry.append("memory_pressure_full_delta_us")

    category, needs_verif, notes = classify_record(src)
    unknown_fields = {k: v for k, v in src.items() if k not in KNOWN_FIELDS}
    confirmed_single = src.get("confirmed_single_oom")

    return {
        "job_id": job_id,
        "task_id": task_id,
        "input_digest": digest,
        "tier": tier,
        "host": host,
        "status": status,
        "failure_phase": None if category == "in_progress" else failure_phase,
        "timestamp": ts_dt.strftime("%Y-%m-%dT%H:%M:%SZ") if ts_dt is not None else None,
        "_ts_sort": ts_dt.timestamp() if ts_dt is not None else float("inf"),
        "category": category,
        "is_failure": category not in ("ok", "cancelled", "in_progress"),
        "confirmed_single_oom": confirmed_single if isinstance(confirmed_single, bool) else None,
        "needs_verification": needs_verif,
        "notes": notes,
        "peak_ram_mb": _opt_float(src.get("peak_ram_mb")),
        "peak_swap_mb": _opt_float(src.get("peak_swap_mb")),
        "compile_peak_ram_mb": compile_peak,
        "compile_peak_swap_mb": _opt_float(src.get("compile_peak_swap_mb")),
        "replay_peak_ram_mb": replay_peak,
        "replay_peak_swap_mb": _opt_float(src.get("replay_peak_swap_mb")),
        "shadow_replay_peak_ram_mb": shadow_peak,
        "compile_seconds": _opt_float(src.get("compile_seconds")),
        "replay_seconds": _opt_float(src.get("replay_seconds")),
        "duration_seconds": _opt_float(src.get("duration_seconds")),
        "compile_backoff_steps": _opt_int(src.get("compile_backoff_steps")),
        "replay_backoff_steps": _opt_int(src.get("replay_backoff_steps")),
        "missing_phase_peak": missing_phase_peak,
        "missing_telemetry": missing_telemetry,
        "telemetry_v8": telemetry_v8,
        "unknown_fields": unknown_fields,
    }


def _inc(bucket: dict[str, int], key: str) -> None:
    bucket[key] = bucket.get(key, 0) + 1


def summarize_metrics(
    records: Sequence[Mapping[str, Any]],
    *,
    since: str | None = None,
    until: str | None = None,
    denominator: str = "all_attempts",
    include_records: bool = False,
) -> dict[str, Any]:
    """Aggregate deduplicated job records within an explicit time window and denominator."""
    if denominator not in VALID_DENOMINATORS:
        raise ValueError(f"denominator must be one of {VALID_DENOMINATORS}, got {denominator!r}")
    since_dt = parse_iso_utc(since) if since is not None else None
    until_dt = parse_iso_utc(until) if until is not None else None
    if since is not None and since_dt is None:
        raise ValueError(f"invalid --since timestamp: {since!r}")
    if until is not None and until_dt is None:
        raise ValueError(f"invalid --until timestamp: {until!r}")

    deduped, dropped, missing_jid = deduplicate_by_job_id(records)
    normalized = [_normalize_record(r) for r in deduped]

    filtered: list[dict[str, Any]] = []
    excluded_outside_window = 0
    for rec in normalized:
        dt = parse_iso_utc(rec["timestamp"])
        if since_dt is not None and (dt is None or dt < since_dt):
            excluded_outside_window += 1
            continue
        if until_dt is not None and (dt is None or dt > until_dt):
            excluded_outside_window += 1
            continue
        filtered.append(rec)

    filtered.sort(key=lambda r: (r["_ts_sort"], r["job_id"]))

    by_category: dict[str, int] = {c: 0 for c in CATEGORIES}
    by_tier: dict[str, int] = {}
    by_host: dict[str, int] = {}
    by_input_digest: dict[str, int] = {}
    by_failure_phase: dict[str, int] = {}
    by_status: dict[str, int] = {}
    missing_telemetry_counts: dict[str, int] = {}
    unknown_fields_seen: dict[str, int] = {}

    seen_failed_tasks: set[str] = set()
    seen_failed_inputs: set[tuple[str, str]] = set()
    first_failures_by_task = 0
    repeat_failures_by_task = 0
    first_failures_by_input = 0
    repeat_failures_by_input = 0
    missing_input_digest_count = 0
    failed_missing_digest = 0
    confirmed_single_oom_count = 0
    failed_task_ids: set[str] = set()

    compile_low_replay_high = 0
    phase_peak_both_present = 0
    missing_phase_peak_count = 0
    replay_timeout_no_mem = 0
    unverified_count = 0
    v8_records_with_any = 0
    compile_backoff_total = 0
    replay_backoff_total = 0
    compile_backoff_present = 0
    replay_backoff_present = 0

    for rec in filtered:
        cat = rec["category"]
        _inc(by_category, cat)
        _inc(by_tier, rec["tier"])
        _inc(by_host, rec["host"])
        if rec["input_digest"] is None:
            missing_input_digest_count += 1
            _inc(by_input_digest, "<missing>")
        else:
            _inc(by_input_digest, rec["input_digest"])
        _inc(by_status, rec["status"])
        if rec["confirmed_single_oom"] is True and cat != "in_progress":
            confirmed_single_oom_count += 1
        if rec["is_failure"]:
            phase_key = rec["failure_phase"] if rec["failure_phase"] is not None else "<missing>"
            _inc(by_failure_phase, phase_key)
            failed_task_ids.add(rec["task_id"])
            if rec["task_id"] not in seen_failed_tasks:
                seen_failed_tasks.add(rec["task_id"])
                first_failures_by_task += 1
            else:
                repeat_failures_by_task += 1
            if rec["input_digest"] is None:
                failed_missing_digest += 1
            else:
                inp_key = (rec["task_id"], rec["input_digest"])
                if inp_key not in seen_failed_inputs:
                    seen_failed_inputs.add(inp_key)
                    first_failures_by_input += 1
                else:
                    repeat_failures_by_input += 1

        if rec["needs_verification"]:
            unverified_count += 1
        if "replay_timeout_without_memory_pressure_evidence" in rec["notes"]:
            replay_timeout_no_mem += 1
        if rec["missing_phase_peak"]:
            missing_phase_peak_count += 1
        else:
            phase_peak_both_present += 1
            if float(rec["replay_peak_ram_mb"]) > float(rec["compile_peak_ram_mb"]):
                compile_low_replay_high += 1

        for mk in rec["missing_telemetry"]:
            _inc(missing_telemetry_counts, mk)
        for uk in rec["unknown_fields"]:
            _inc(unknown_fields_seen, uk)

        tv8 = rec["telemetry_v8"]
        if any(
            tv8[k] is not None
            for k in ("anon_bytes", "file_bytes", "pswpin", "pswpout", "events_oom_kill", "psi_full_delta_us")
        ):
            v8_records_with_any += 1

        if rec["compile_backoff_steps"] is not None:
            compile_backoff_present += 1
            compile_backoff_total += rec["compile_backoff_steps"]
        if rec["replay_backoff_steps"] is not None:
            replay_backoff_present += 1
            replay_backoff_total += rec["replay_backoff_steps"]

    attempts = len(filtered)
    denom_count = attempts
    if denominator == "completed":
        denom_count = attempts - by_category["cancelled"] - by_category["in_progress"]
    warnings: list[str] = []
    if denominator == "rejected_subset":
        warnings.append(
            "Denominator is a rejected subset; do NOT interpret ratios as overall fleet failure rate."
        )
    if by_category["unverified_oom_flag"] > 0:
        warnings.append(
            f"{by_category['unverified_oom_flag']} record(s) carry oom_killed/oom labels without "
            "cgroup oom_kill evidence and are separated under unverified_oom_flag."
        )
    if missing_phase_peak_count > 0:
        warnings.append(
            f"{missing_phase_peak_count} record(s) lack per-phase peak telemetry; "
            "job-level peak_ram_mb was NOT extrapolated to compile or replay phase peaks."
        )
    if missing_jid > 0:
        warnings.append(f"{missing_jid} record(s) lacked job_id and could not be deduplicated.")
    if missing_input_digest_count > 0:
        warnings.append(
            f"{missing_input_digest_count} record(s) lacked input_digest/source_digest/bundle_sha256 "
            "and were excluded from per-input failure deduplication."
        )

    failed_attempts = sum(1 for r in filtered if r["is_failure"])
    all_failed_missing_digest = failed_attempts > 0 and failed_missing_digest == failed_attempts
    timestamps = [r["timestamp"] for r in filtered if r["timestamp"] is not None]
    report: dict[str, Any] = {
        "schema_version": schema.SCHEMA_VERSION,
        "window": {
            "since": since,
            "until": until,
            "observed_min": min(timestamps) if timestamps else None,
            "observed_max": max(timestamps) if timestamps else None,
            "excluded_outside_window": excluded_outside_window,
        },
        "denominator": {
            "kind": denominator,
            "count": denom_count,
        },
        "deduplication": {
            "raw_records": len(records),
            "duplicates_dropped": dropped,
            "missing_job_id": missing_jid,
            "unique_records": len(deduped),
        },
        "totals": {
            "attempts": attempts,
            "unique_task_ids": len({r["task_id"] for r in filtered}),
            "unique_input_digests": len({r["input_digest"] for r in filtered if r["input_digest"] is not None}),
            "missing_input_digest_attempts": missing_input_digest_count,
            "failed_attempts": failed_attempts,
            "cancelled_attempts": by_category["cancelled"],
            "in_progress_attempts": by_category["in_progress"],
            "confirmed_single_oom_attempts": confirmed_single_oom_count,
            "failed_unique_task_ids": len(failed_task_ids),
            "first_failures": first_failures_by_task,
            "repeat_failures": repeat_failures_by_task,
            "first_failures_by_input": None if all_failed_missing_digest else first_failures_by_input,
            "repeat_failures_by_input": None if all_failed_missing_digest else repeat_failures_by_input,
            "failed_attempts_missing_input_digest": failed_missing_digest,
            "needs_verification": unverified_count,
        },
        "by_category": by_category,
        "by_tier": by_tier,
        "by_host": by_host,
        "by_input_digest": by_input_digest,
        "by_failure_phase": by_failure_phase,
        "by_status": by_status,
        "phase_peaks": {
            "both_present": phase_peak_both_present,
            "compile_low_replay_high": compile_low_replay_high,
            "missing_phase_peak": missing_phase_peak_count,
            "replay_timeout_without_mem_evidence": replay_timeout_no_mem,
        },
        "backoff": {
            "compile_backoff_records": compile_backoff_present,
            "compile_backoff_steps_sum": compile_backoff_total,
            "replay_backoff_records": replay_backoff_present,
            "replay_backoff_steps_sum": replay_backoff_total,
        },
        "telemetry_v8_coverage": {
            "records_with_any_v8_field": v8_records_with_any,
            "missing_telemetry_counts": missing_telemetry_counts,
        },
        "unknown_fields_seen": unknown_fields_seen,
        "warnings": warnings,
    }
    if include_records:
        report["records"] = [{k: v for k, v in r.items() if k != "_ts_sort"} for r in filtered]
    return report


def anonymize_report_hosts(report: dict[str, Any]) -> None:
    """Replace host keys with contiguous worker labels without leaking unknown_host rank or sensitive fields."""
    by_host = report.get("by_host")
    if not isinstance(by_host, dict):
        return
    anon_map: dict[str, str] = {}
    anon_counts: dict[str, int] = {}
    real_hosts = sorted(hk for hk in by_host if hk != "unknown_host")
    for idx, hk in enumerate(real_hosts, start=1):
        label = f"worker-{idx:03d}"
        anon_map[hk] = label
        anon_counts[label] = anon_counts.get(label, 0) + int(by_host[hk])
    if "unknown_host" in by_host:
        anon_map["unknown_host"] = "unknown_host"
        anon_counts["unknown_host"] = int(by_host["unknown_host"])
    report["by_host"] = anon_counts
    records = report.get("records")
    if isinstance(records, list):
        for rec in records:
            if not isinstance(rec, dict):
                continue
            if rec.get("host") in anon_map:
                rec["host"] = anon_map[rec["host"]]
            unknown = rec.get("unknown_fields")
            if isinstance(unknown, dict):
                for key in list(unknown):
                    if key.lower() in _SENSITIVE_FIELDS:
                        del unknown[key]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", type=Path, nargs="+", help="JSON files (list or paginated metrics response)")
    parser.add_argument("--since", default=None, help="Inclusive ISO-8601 UTC window start")
    parser.add_argument("--until", default=None, help="Inclusive ISO-8601 UTC window end")
    parser.add_argument("--denominator", choices=VALID_DENOMINATORS, default="all_attempts")
    parser.add_argument("--include-records", action="store_true")
    parser.add_argument("--anonymize-hosts", action="store_true", help="Replace worker/host keys with deterministic anonymous labels")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)

    raw = load_records_from_files(args.files)
    report = summarize_metrics(
        raw,
        since=args.since,
        until=args.until,
        denominator=args.denominator,
        include_records=args.include_records,
    )
    if args.anonymize_hosts:
        anonymize_report_hosts(report)
    if args.out is not None:
        schema.write_json_atomic(args.out, report)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
