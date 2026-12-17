"""Subprocess runner with timeout cleanup and evidence-based failure classification (#3, #4)."""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
from typing import Any, Callable, Mapping, Sequence

from . import peak_calib, schema

FAILURE_REASONS = (
    "ok",
    "cgroup_oom",
    "thrash_abort",
    "lean_mem_limit",
    "heartbeat_exhausted",
    "wall_timeout",
    "cancelled",
    "compile_error",
    "replay_failed",
    "unknown_termination",
)

REPLAY_PHASES = frozenset({"replay", "formal_replay", "shadow_replay", "leck", "shadow_leck"})

_LEAN_MEM_RE = re.compile(
    r"(?:excessive memory consumption|maximum memory consumption|max_memory|"
    r"INTERNAL PANIC:\s*out of memory)",
    re.IGNORECASE,
)
_HEARTBEAT_RE = re.compile(
    r"(?:\(deterministic\)\s*timeout|maximum number of heartbeats)",
    re.IGNORECASE,
)
_DIAGNOSTIC_RE = re.compile(
    r"(?:^error:|:\d+:\d+:\s*error:|unknown identifier|type mismatch|"
    r"failed to|unsolved goals|replay failed|verification failed|invalid)",
    re.IGNORECASE | re.MULTILINE,
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _positive_int(mapping: Mapping[str, Any] | None, key: str) -> int:
    if not isinstance(mapping, Mapping):
        return 0
    val = mapping.get(key)
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return 0
    return int(val) if val > 0 else 0


def _is_sigkill(returncode: int | None, signal_num: int | None) -> bool:
    if signal_num == 9:
        return True
    if returncode in (-9, 137):
        return True
    return False


def _is_signal_or_crash_exit(returncode: int | None, signal_num: int | None) -> bool:
    if signal_num is not None and signal_num > 0:
        return True
    if returncode is None:
        return True
    if returncode < 0 or returncode >= 128:
        return True
    if returncode > 0x7FFFFFFF:
        return True
    return False


def classify_outcome(
    *,
    returncode: int | None,
    log_text: str = "",
    phase: str = "compile",
    timed_out: bool = False,
    cancelled: bool = False,
    signal_num: int | None = None,
    cgroup_events: Mapping[str, Any] | None = None,
    thrash_abort: bool = False,
    thrash_evidence: Mapping[str, Any] | None = None,
    audit_ok: bool | None = None,
    audit_errors: Sequence[str] | None = None,
    structured_flags: Mapping[str, Any] | None = None,
    concurrency: int = 1,
) -> dict[str, Any]:
    """Classify a single execution strictly from recorded evidence.

    Exit 137 / SIGKILL alone (or a bare legacy ``oom_killed=True`` without
    cgroup OOM event evidence) NEVER produces ``cgroup_oom``.
    """
    evidence: list[str] = []
    gaps: list[str] = []
    is_replay = phase.lower() in REPLAY_PHASES
    flags = structured_flags if isinstance(structured_flags, Mapping) else {}

    def _result(
        reason: str,
        source: str,
        *,
        confirmed_single_run_oom: bool = False,
        triggers_oom_cooldown: bool = False,
        needs_verification: bool = False,
    ) -> dict[str, Any]:
        return {
            "reason": reason,
            "phase": phase,
            "evidence_source": source,
            "evidence": evidence,
            "evidence_gaps": gaps,
            "confirmed_single_run_oom": confirmed_single_run_oom,
            "triggers_oom_cooldown": triggers_oom_cooldown,
            "needs_verification": needs_verification,
            "concurrency": concurrency,
        }

    if cancelled:
        evidence.append("explicit_cancel_flag")
        return _result("cancelled", "caller_cancel")

    if thrash_abort or (isinstance(thrash_evidence, Mapping) and bool(thrash_evidence.get("aborted"))):
        evidence.append("thrash_monitor_abort")
        if isinstance(thrash_evidence, Mapping):
            for k in ("psi_full_delta_us", "pswpout_delta", "reason"):
                if k in thrash_evidence:
                    evidence.append(f"{k}={thrash_evidence[k]}")
        return _result("thrash_abort", "thrash_monitor")

    oom_kill = _positive_int(cgroup_events, "oom_kill")
    oom_group_kill = _positive_int(cgroup_events, "oom_group_kill")
    oom_count = _positive_int(cgroup_events, "oom")
    if oom_kill > 0 or oom_group_kill > 0:
        if oom_kill > 0:
            evidence.append(f"cgroup.oom_kill={oom_kill}")
        if oom_group_kill > 0:
            evidence.append(f"cgroup.oom_group_kill={oom_group_kill}")
        if oom_count > 0:
            evidence.append(f"cgroup.oom={oom_count}")
        single = concurrency == 1
        if not single:
            gaps.append(f"concurrency={concurrency}; concurrent contention not excluded")
        return _result(
            "cgroup_oom",
            "cgroup_events",
            confirmed_single_run_oom=single,
            triggers_oom_cooldown=single and not is_replay,
        )

    if timed_out:
        evidence.append("runner_wall_timeout")
        if is_replay:
            gaps.append("replay_timeout_not_attributed_to_memory_without_pressure_evidence")
        return _result("wall_timeout", "runner_timeout")

    if returncode == 0:
        if audit_ok is False:
            evidence.append("audit_failed")
            if audit_errors:
                evidence.extend(str(e) for e in audit_errors)
            reason = "replay_failed" if is_replay else "compile_error"
            return _result(reason, "audit")
        evidence.append("exit_code=0")
        if audit_ok is True:
            evidence.append("audit_passed")
        return _result("ok", "exit_status")

    sigkill = _is_sigkill(returncode, signal_num)

    # Lean's own -M / runtime memory limit check (never triggered by bare SIGKILL).
    if not sigkill and (_LEAN_MEM_RE.search(log_text) or bool(flags.get("lean_mem_limit"))):
        evidence.append("lean_memory_limit_diagnostic")
        single = concurrency == 1
        return _result(
            "lean_mem_limit",
            "lean_stderr" if _LEAN_MEM_RE.search(log_text) else "structured_flag",
            confirmed_single_run_oom=single,
            triggers_oom_cooldown=single and not is_replay,
        )

    if not sigkill and (_HEARTBEAT_RE.search(log_text) or bool(flags.get("heartbeat_exhausted"))):
        evidence.append("lean_heartbeat_exhausted_diagnostic")
        return _result("heartbeat_exhausted", "lean_stderr")

    if sigkill:
        evidence.append(f"returncode={returncode}")
        if signal_num is not None:
            evidence.append(f"signal={signal_num}")
        if flags.get("oom_killed"):
            evidence.append("legacy_oom_killed_flag_without_cgroup_event")
        gaps.append(
            "exit 137/SIGKILL without cgroup oom_kill or oom_group_kill event; "
            "cannot distinguish kernel OOM, thrash abort, or external kill"
        )
        return _result("unknown_termination", "signal_only", needs_verification=True)

    if flags.get("oom_killed"):
        evidence.append("legacy_oom_killed_flag_without_cgroup_event")
        gaps.append("oom_killed flag lacks cgroup oom_kill evidence; retaining unknown_termination")
        return _result("unknown_termination", "unverified_flag", needs_verification=True)

    if _is_signal_or_crash_exit(returncode, signal_num):
        evidence.append(f"returncode={returncode}")
        if signal_num is not None:
            evidence.append(f"signal={signal_num}")
        gaps.append("signal_or_abnormal_exit_without_classified_evidence")
        return _result("unknown_termination", "signal_or_crash", needs_verification=True)

    # Regular small non-zero exit code (e.g., 1 or 2).
    if is_replay:
        if log_text.strip() or audit_ok is False:
            evidence.append(f"replay_exit_code={returncode}")
            return _result("replay_failed", "exit_and_log")
        gaps.append(f"replay_exit_code={returncode}_without_log_diagnostic")
        return _result("unknown_termination", "exit_without_diagnostic", needs_verification=True)

    if audit_ok is False:
        evidence.append(f"exit_code={returncode}")
        evidence.append("audit_failed")
        return _result("compile_error", "audit")

    if _DIAGNOSTIC_RE.search(log_text):
        evidence.append(f"exit_code={returncode}")
        evidence.append("compiler_error_diagnostic")
        return _result("compile_error", "exit_and_log")

    if log_text.strip():
        evidence.append(f"exit_code={returncode}")
        evidence.append("non_empty_log_output")
        return _result("compile_error", "exit_and_log")

    evidence.append(f"exit_code={returncode}")
    gaps.append("non_zero_exit_with_empty_log_and_no_evidence")
    return _result("unknown_termination", "exit_without_diagnostic", needs_verification=True)


def classify_retry_disposition(attempts: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Differentiate backoff recovery, repeat single-run OOM, and replay failure (#4)."""
    if not attempts:
        return {"disposition": "no_attempts", "triggers_cooldown": False, "details": []}

    parsed = []
    for att in attempts:
        cls = att.get("classification") if isinstance(att.get("classification"), Mapping) else att
        reason = str(cls.get("reason") or att.get("status") or "unknown_termination")
        phase = str(cls.get("phase") or att.get("phase") or "compile").lower()
        conc = int(cls.get("concurrency") or att.get("concurrency") or 1)
        confirmed = bool(cls.get("confirmed_single_run_oom", False))
        parsed.append({"reason": reason, "phase": phase, "concurrency": conc, "confirmed": confirmed})

    last = parsed[-1]
    had_parallel_resource_fail = any(
        p["concurrency"] > 1 and p["reason"] in ("cgroup_oom", "thrash_abort", "lean_mem_limit")
        for p in parsed[:-1]
    )
    if last["reason"] == "ok":
        if had_parallel_resource_fail and last["concurrency"] == 1:
            return {
                "disposition": "backoff_recovered_no_cooldown",
                "triggers_cooldown": False,
                "details": ["parallel resource failure recovered at concurrency=1"],
            }
        return {"disposition": "succeeded", "triggers_cooldown": False, "details": []}

    if last["phase"] in REPLAY_PHASES:
        return {
            "disposition": "replay_failure_separate_from_compile",
            "triggers_cooldown": False,
            "details": [f"failed in replay phase ({last['phase']}) with {last['reason']}"],
        }

    confirmed_single_compile_ooms = [
        p
        for p in parsed
        if p["phase"] not in REPLAY_PHASES
        and p["concurrency"] == 1
        and p["confirmed"]
        and p["reason"] in ("cgroup_oom", "lean_mem_limit")
    ]
    if confirmed_single_compile_ooms:
        return {
            "disposition": "single_run_oom_cooldown_or_redirect",
            "triggers_cooldown": True,
            "confirmed_count": len(confirmed_single_compile_ooms),
            "details": [f"{len(confirmed_single_compile_ooms)} confirmed single-run OOM/mem-limit failure(s)"],
        }

    if last["reason"] == "thrash_abort":
        return {
            "disposition": "host_pressure_backoff_no_single_run_cooldown",
            "triggers_cooldown": False,
            "details": ["aborted due to host thrash pressure"],
        }

    if last["reason"] == "unknown_termination":
        return {
            "disposition": "unknown_hold_no_cooldown",
            "triggers_cooldown": False,
            "details": ["insufficient evidence for OOM cooldown"],
        }

    if last["reason"] in ("compile_error", "heartbeat_exhausted"):
        return {
            "disposition": "deterministic_reject",
            "triggers_cooldown": False,
            "details": [last["reason"]],
        }

    if last["reason"] == "cancelled":
        return {"disposition": "cancelled", "triggers_cooldown": False, "details": []}

    return {
        "disposition": "timeout_or_retry_review",
        "triggers_cooldown": False,
        "details": [last["reason"]],
    }


def terminate_process_tree(proc: subprocess.Popen[Any], grace_seconds: float = 0.5) -> None:
    """Terminate a spawned process and its descendants cleanly on Windows or POSIX."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
        except OSError:
            pass
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        return

    # POSIX: child was started in its own session/process group.
    try:
        pgid = os.getpgid(proc.pid)
    except OSError:
        pgid = None
    if pgid is not None:
        try:
            os.killpg(pgid, signal.SIGTERM)
        except OSError:
            pass
    else:
        try:
            proc.terminate()
        except OSError:
            pass

    deadline = time.monotonic() + max(0.0, grace_seconds)
    while proc.poll() is None and time.monotonic() < deadline:
        time.sleep(0.02)

    if proc.poll() is None:
        if pgid is not None:
            try:
                os.killpg(pgid, signal.SIGKILL)
            except OSError:
                pass
        else:
            try:
                proc.kill()
            except OSError:
                pass


def run_command_measured(
    cmd: Sequence[str],
    *,
    cwd: Path,
    log_path: Path,
    out_dir: Path | None = None,
    timeout: float | None = None,
    env: Mapping[str, str] | None = None,
    phase: str = "compile",
    poll_interval: float = 0.005,
    concurrency: int = 1,
    cancelled: bool = False,
    cgroup_events_fn: Callable[[], Mapping[str, Any] | None] | None = None,
    cgroup_memory_fn: Callable[[], Mapping[str, Any] | None] | None = None,
    thrash_evidence: Mapping[str, Any] | None = None,
    artifact_paths: Mapping[str, Path] | None = None,
    audit_fn: Callable[[str], Mapping[str, Any]] | None = None,
    query_win_fn: Callable[[Any], int | None] | None = None,
) -> dict[str, Any]:
    """Execute cmd in a fresh subprocess, measure peak memory, and classify outcome."""
    base_dir = out_dir or cwd
    log_path.parent.mkdir(parents=True, exist_ok=True)
    started_at = _utc_now_iso()
    started = time.perf_counter()

    mem = schema.empty_memory_record()
    mem["measurement"] = peak_calib.measurement_metadata(
        sys.platform,
        executable=cmd[0] if cmd else None,
        poll_interval=poll_interval if os.name == "nt" else None,
    )

    artifacts: dict[str, str] = {"log": schema.sanitize_relpath(log_path, base_dir)}
    if artifact_paths:
        for k, p in artifact_paths.items():
            artifacts[k] = schema.sanitize_relpath(p, base_dir)

    if cancelled:
        log_path.write_text("", encoding="utf-8")
        cls = classify_outcome(
            returncode=None,
            log_text="",
            phase=phase,
            cancelled=True,
            concurrency=concurrency,
        )
        mem["missing_reason"] = "cancelled_before_start"
        return {
            "phase": phase,
            "command": schema.sanitize_command(cmd, base_dir),
            "started_at": started_at,
            "finished_at": _utc_now_iso(),
            "seconds": 0.0,
            "returncode": None,
            "signal": None,
            "timed_out": False,
            "ok": False,
            "status": cls["reason"],
            "peak_mib": None,
            "memory": mem,
            "classification": cls,
            "artifacts": artifacts,
            "audit": None,
        }

    run_env = os.environ.copy()
    if env:
        run_env.update(env)

    popen_kwargs: dict[str, Any] = {}
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True

    peak_bytes: int | None = None
    timed_out = False
    returncode: int | None = None
    signal_num: int | None = None
    sample_detail: dict[str, Any] = {}

    with log_path.open("wb") as output, subprocess.Popen(
        list(cmd),
        cwd=str(cwd),
        stdout=output,
        stderr=subprocess.STDOUT,
        env=run_env,
        **popen_kwargs,
    ) as proc:
        deadline = (time.monotonic() + timeout) if timeout is not None else None
        if os.name == "nt":
            peak_bytes, sample_detail = peak_calib.sample_windows_peak(
                proc,
                query_fn=query_win_fn,
                poll_interval=poll_interval,
                deadline=deadline,
            )
            timed_out = bool(sample_detail.get("timed_out"))
            if timed_out:
                terminate_process_tree(proc)
                # Try one post-kill probe while handle is still open.
                if peak_bytes is None and getattr(proc, "_handle", None) is not None:
                    qfn = query_win_fn or peak_calib.query_windows_working_set_bytes
                    try:
                        peak_bytes = peak_calib.windows_working_set_to_bytes(qfn(proc._handle))
                    except OSError:
                        pass
            returncode = proc.returncode
            mem["peak_source"] = "windows_peak_working_set" if peak_bytes is not None else None
            mem["missing_reason"] = None if peak_bytes is not None else sample_detail.get("missing_reason")
        else:
            usage = None
            status_word = None
            while True:
                pid, st, rusage = os.wait4(proc.pid, os.WNOHANG if deadline is not None else 0)
                if pid != 0:
                    status_word = st
                    usage = rusage
                    break
                if deadline is not None:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        timed_out = True
                        terminate_process_tree(proc)
                        try:
                            _, status_word, usage = os.wait4(proc.pid, 0)
                        except ChildProcessError:
                            status_word = None
                            usage = None
                        break
                    time.sleep(min(poll_interval, rem))
            if status_word is not None:
                returncode = os.waitstatus_to_exitcode(status_word)
                proc.returncode = returncode
                if os.WIFSIGNALED(status_word):
                    signal_num = int(os.WTERMSIG(status_word))
                elif returncode is not None and returncode < 0:
                    signal_num = -returncode
            else:
                returncode = proc.returncode if proc.returncode is not None else -9
                if returncode < 0:
                    signal_num = -returncode
            raw_rss = getattr(usage, "ru_maxrss", None) if usage is not None else None
            peak_bytes = peak_calib.ru_maxrss_to_bytes(raw_rss, sys.platform)
            sample_detail = {"raw_ru_maxrss": raw_rss}
            mem["peak_source"] = "wait4_ru_maxrss" if peak_bytes is not None else None
            mem["missing_reason"] = None if peak_bytes is not None else "ru_maxrss_non_positive"

    seconds = round(time.perf_counter() - started, 3)
    finished_at = _utc_now_iso()

    mem["peak_rss_bytes"] = peak_bytes
    mem["peak_mib"] = peak_calib.bytes_to_mib(peak_bytes)
    mem["sample_detail"] = sample_detail

    if cgroup_memory_fn is not None:
        cg_mem = cgroup_memory_fn() or {}
        for key in ("ram_anon_bytes", "ram_file_bytes", "cgroup_ram_peak_bytes", "swap_peak_bytes", "rss_sampled_bytes"):
            if key in cg_mem:
                val = cg_mem[key]
                mem[key] = int(val) if isinstance(val, (int, float)) and not isinstance(val, bool) else None

    log_text = log_path.read_text(encoding="utf-8", errors="replace")

    audit_result: dict[str, Any] | None = None
    audit_ok: bool | None = None
    audit_errors: list[str] = []
    if audit_fn is not None:
        audit_result = dict(audit_fn(log_text))
        audit_ok = bool(audit_result.get("ok", False))
        if not audit_ok:
            audit_errors = [str(e) for e in audit_result.get("errors", [])]

    cg_events = cgroup_events_fn() if cgroup_events_fn is not None else None
    cls = classify_outcome(
        returncode=returncode,
        log_text=log_text,
        phase=phase,
        timed_out=timed_out,
        cancelled=False,
        signal_num=signal_num,
        cgroup_events=cg_events,
        thrash_abort=bool(thrash_evidence and thrash_evidence.get("aborted")),
        thrash_evidence=thrash_evidence,
        audit_ok=audit_ok,
        audit_errors=audit_errors,
        concurrency=concurrency,
    )
    ok = cls["reason"] == "ok"
    # Never report 0.0 MiB for a failed/unmeasured sample.
    peak_mib = mem["peak_mib"] if (mem["peak_mib"] is not None and mem["peak_mib"] > 0.0) else None
    mem["peak_mib"] = peak_mib

    return {
        "phase": phase,
        "command": schema.sanitize_command(cmd, base_dir),
        "started_at": started_at,
        "finished_at": finished_at,
        "seconds": seconds,
        "returncode": returncode,
        "signal": signal_num,
        "timed_out": timed_out,
        "ok": ok,
        "status": cls["reason"],
        "peak_mib": peak_mib,
        "memory": mem,
        "classification": cls,
        "artifacts": artifacts,
        "audit": audit_result,
    }
