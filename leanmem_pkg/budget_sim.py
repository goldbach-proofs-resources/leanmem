"""Cross-tier host memory budget and fairness regression simulator (#17)."""

from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import threading
from typing import Any, Mapping, Sequence

from . import metrics_report, schema

PHASES = ("dep", "compile", "formal_leck", "shadow_leck")
VALID_MODES = ("enforce", "record", "off")


@dataclass(frozen=True)
class PhaseSpec:
    """One execution phase of a job.

    Admission MUST inspect only `prestart_estimate_mb` (plus task history);
    `actual_peak_mb` and `actual_curve_mb` are strictly hidden from admission.
    """

    phase: str
    duration_s: float
    prestart_estimate_mb: float
    actual_peak_mb: float
    initial_mb: float | None = None
    concurrency: int = 1
    crash_at_s: float | None = None
    timeout_s: float | None = None


@dataclass(frozen=True)
class JobSpec:
    job_id: str
    task_id: str
    tier: str
    arrival_s: float
    phases: tuple[PhaseSpec, ...]
    priority: int = 0
    shadow_enabled: bool = False


@dataclass(frozen=True)
class AdmissionRequest:
    """Pre-start information only; never carries future runtime peak."""

    job_id: str
    task_id: str
    tier: str
    phase: str
    prestart_estimate_mb: float
    concurrency: int = 1
    arrival_s: float = 0.0
    enqueued_s: float = 0.0
    priority: int = 0
    lease_ttl_s: float = 60.0


@dataclass
class Reservation:
    lease_id: str
    job_id: str
    task_id: str
    tier: str
    phase: str
    estimated_mb: float
    current_mb: float
    concurrency: int
    started_at: float
    lease_expires_at: float
    frozen: bool = False

    def remaining_reserve_mb(self) -> float:
        return max(0.0, self.estimated_mb - self.current_mb)


@dataclass(frozen=True)
class SimConfig:
    parent_limit_mb: float = 32768.0
    safety_margin_mb: float = 2048.0
    host_base_mb: float = 1024.0
    psi_threshold: float = 0.25
    mode: str = "enforce"
    history_maxlen: int = 8
    starvation_wait_s: float = 20.0
    floor_active: int = 1
    tick_s: float = 1.0
    max_retries: int = 2
    lease_ttl_s: float = 120.0
    max_sim_time_s: float = 10000.0


class HostBudgetController:
    """Thread-safe cross-tier host parent-cgroup admission & reservation tracker."""

    def __init__(self, config: SimConfig | None = None) -> None:
        self.config = config or SimConfig()
        if self.config.mode not in VALID_MODES:
            raise ValueError(f"mode must be one of {VALID_MODES}")
        if self.config.history_maxlen < 8:
            raise ValueError("history_maxlen must be >= 8")
        self._lock = threading.Lock()
        self._next_lease = 1
        self.active: dict[str, Reservation] = {}
        # Retained across backoff rounds and 1j downgrades (never cleared on backoff).
        self.recent_peaks: dict[tuple[str, str], deque[float]] = {}
        self.released_history: set[str] = set()
        self.record_mode_would_block = 0
        self.reaped_leases = 0
        self.freeze_count = 0
        self.double_count_violations = 0
        self.freeze_release_violations = 0

    def record_peak(self, task_id: str, phase: str, peak_mb: float) -> None:
        if peak_mb <= 0:
            return
        with self._lock:
            dq = self.recent_peaks.get((task_id, phase))
            if dq is None:
                dq = deque(maxlen=self.config.history_maxlen)
                self.recent_peaks[(task_id, phase)] = dq
            dq.append(float(peak_mb))

    def get_recent_peaks(self, task_id: str, phase: str) -> list[float]:
        with self._lock:
            dq = self.recent_peaks.get((task_id, phase))
            return list(dq) if dq is not None else []

    def effective_estimate_mb(self, req: AdmissionRequest) -> float:
        """Compute pre-start estimate using only request estimate and recorded past peaks."""
        est = float(req.prestart_estimate_mb)
        dq = self.recent_peaks.get((req.task_id, req.phase))
        if dq:
            est = max(est, max(dq))
        return max(0.0, est)

    def _remaining_reserve_sum_locked(self) -> float:
        return sum(r.remaining_reserve_mb() for r in self.active.values())

    def remaining_reserve_mb(self) -> float:
        with self._lock:
            return self._remaining_reserve_sum_locked()

    def effective_committed_mb(self, parent_used_mb: float) -> float:
        """parent_used + sum(max(0, est - cur)) across all active (including frozen) leases."""
        with self._lock:
            return float(parent_used_mb) + self._remaining_reserve_sum_locked()

    def check_no_double_count(self, parent_used_mb: float) -> bool:
        """Verify effective_committed never adds full est on top of current usage."""
        with self._lock:
            sum_cur = sum(r.current_mb for r in self.active.values())
            sum_est = sum(r.estimated_mb for r in self.active.values())
            rem = self._remaining_reserve_sum_locked()
            # When parent_used == host_base + sum_cur and cur <= est, effective == host_base + sum_est.
            expected_non_base = sum(max(r.estimated_mb, r.current_mb) for r in self.active.values())
            actual_non_base = sum_cur + rem
            ok = abs(actual_non_base - expected_non_base) < 1e-6 and rem <= sum_est + 1e-6
            if not ok:
                self.double_count_violations += 1
            return ok

    def update_current(self, lease_id: str, current_mb: float) -> None:
        with self._lock:
            res = self.active.get(lease_id)
            if res is not None:
                res.current_mb = max(0.0, float(current_mb))

    def freeze(self, lease_id: str, parent_used_mb: float | None = None) -> bool:
        """Freeze a reservation: pauses execution, MUST NOT release reservation."""
        with self._lock:
            res = self.active.get(lease_id)
            if res is None:
                return False
            before_rem = self._remaining_reserve_sum_locked()
            res.frozen = True
            self.freeze_count += 1
            after_rem = self._remaining_reserve_sum_locked()
            if lease_id not in self.active or abs(after_rem - before_rem) > 1e-9:
                self.freeze_release_violations += 1
            if parent_used_mb is not None:
                _ = parent_used_mb
            return True

    def unfreeze(self, lease_id: str) -> bool:
        with self._lock:
            res = self.active.get(lease_id)
            if res is None:
                return False
            res.frozen = False
            return True

    def try_admit(
        self,
        req: AdmissionRequest,
        *,
        now: float,
        parent_used_mb: float,
        psi_full: float = 0.0,
    ) -> tuple[bool, Reservation | None, str]:
        """Atomically test & claim a reservation on the shared parent cgroup."""
        with self._lock:
            est = self.effective_estimate_mb(req)
            available_total = self.config.parent_limit_mb - self.config.host_base_mb
            if est > available_total:
                return (False, None, "redirect_exceeds_host_limit")

            if self.config.mode == "off":
                res = self._grant_locked(req, est, now)
                return (True, res, "admitted_mode_off")

            rem = self._remaining_reserve_sum_locked()
            committed = float(parent_used_mb) + rem
            active_count = len(self.active)
            # Floor of 1: allow one job when idle if it fits within the hard parent limit.
            if active_count < self.config.floor_active and (float(parent_used_mb) + est) <= self.config.parent_limit_mb:
                res = self._grant_locked(req, est, now)
                return (True, res, "admitted_floor_of_one")

            would_block_reason: str | None = None
            if psi_full >= self.config.psi_threshold:
                would_block_reason = "psi_pressure"
            elif committed + est + self.config.safety_margin_mb > self.config.parent_limit_mb:
                would_block_reason = "insufficient_host_budget"

            if would_block_reason is not None:
                if self.config.mode == "record":
                    self.record_mode_would_block += 1
                    res = self._grant_locked(req, est, now)
                    return (True, res, f"admitted_record_would_block:{would_block_reason}")
                return (False, None, would_block_reason)

            res = self._grant_locked(req, est, now)
            return (True, res, "admitted")

    def _grant_locked(self, req: AdmissionRequest, est: float, now: float) -> Reservation:
        lid = f"lease-{self._next_lease:06d}"
        self._next_lease += 1
        res = Reservation(
            lease_id=lid,
            job_id=req.job_id,
            task_id=req.task_id,
            tier=req.tier,
            phase=req.phase,
            estimated_mb=est,
            current_mb=0.0,
            concurrency=req.concurrency,
            started_at=now,
            lease_expires_at=now + max(1.0, float(req.lease_ttl_s)),
        )
        self.active[lid] = res
        return res

    def release(self, lease_id: str, reason: str = "completed") -> bool:
        """Idempotently release a reservation (safe under lease replay)."""
        _ = reason
        with self._lock:
            res = self.active.pop(lease_id, None)
            if res is None:
                return False
            self.released_history.add(lease_id)
            return True

    def handoff(
        self,
        old_lease_id: str,
        new_req: AdmissionRequest,
        *,
        now: float,
        parent_used_after_old_mb: float,
        psi_full: float = 0.0,
    ) -> tuple[bool, Reservation | None, str]:
        """Release old phase lease and immediately request the next phase lease.

        Always releases `old_lease_id` even if `new_req` cannot be admitted yet.
        """
        self.release(old_lease_id, reason="handoff")
        return self.try_admit(
            new_req,
            now=now,
            parent_used_mb=parent_used_after_old_mb,
            psi_full=psi_full,
        )

    def reap_expired_leases(self, now: float) -> list[str]:
        with self._lock:
            expired = [lid for lid, r in self.active.items() if r.lease_expires_at <= now]
            for lid in expired:
                del self.active[lid]
                self.released_history.add(lid)
                self.reaped_leases += 1
            return expired

    def leaked_count(self) -> int:
        with self._lock:
            return len(self.active)


@dataclass
class _RunningPhase:
    job: JobSpec
    phase_idx: int
    spec: PhaseSpec
    lease: Reservation
    elapsed_s: float = 0.0
    wall_s: float = 0.0
    peak_observed_mb: float = 0.0
    retries: int = 0
    concurrency: int = 1
    did_crash: bool = False


@dataclass
class _WaitingPhase:
    job: JobSpec
    phase_idx: int
    spec: PhaseSpec
    enqueued_s: float
    retries: int = 0
    concurrency: int = 1


def _percentile(sorted_vals: Sequence[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = (len(sorted_vals) - 1) * p
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return float(sorted_vals[lo])
    return float(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo))


def run_simulation(
    workload: Sequence[JobSpec],
    config: SimConfig | None = None,
    *,
    freeze_on_pressure: bool = False,
) -> dict[str, Any]:
    """Run a deterministic discrete-time simulation on a shared parent cgroup."""
    cfg = config or SimConfig()
    ctrl = HostBudgetController(cfg)

    pending_arrivals = sorted(workload, key=lambda j: (j.arrival_s, j.job_id))
    arr_idx = 0
    waiting: list[_WaitingPhase] = []
    running: list[_RunningPhase] = []

    job_stats: dict[str, dict[str, Any]] = {
        j.job_id: {
            "job_id": j.job_id,
            "task_id": j.task_id,
            "tier": j.tier,
            "arrival_s": j.arrival_s,
            "status": "pending",
            "wait_seconds": 0.0,
            "run_seconds": 0.0,
            "rework_seconds": 0.0,
            "pressure_events": 0,
            "peak_observed_mb": 0.0,
            "redirected": False,
            "finished_at": None,
            "phases_completed": [],
        }
        for j in workload
    }

    peak_parent_used = cfg.host_base_mb
    peak_effective_committed = cfg.host_base_mb
    overload_events = 0
    pressure_seconds = 0.0
    delayed_admissions = 0
    starvation_blocks = 0
    crashed_leases = 0
    timed_out_phases = 0
    now = 0.0
    last_activity = 0.0

    def _parent_used() -> float:
        return cfg.host_base_mb + sum(rp.lease.current_mb for rp in running)

    while (arr_idx < len(pending_arrivals) or waiting or running) and now <= cfg.max_sim_time_s:
        # 1. Enqueue arrivals.
        while arr_idx < len(pending_arrivals) and pending_arrivals[arr_idx].arrival_s <= now + 1e-9:
            job = pending_arrivals[arr_idx]
            arr_idx += 1
            if not job.phases:
                job_stats[job.job_id]["status"] = "completed"
                job_stats[job.job_id]["finished_at"] = now
                continue
            p0 = job.phases[0]
            waiting.append(_WaitingPhase(job=job, phase_idx=0, spec=p0, enqueued_s=now, concurrency=p0.concurrency))
            job_stats[job.job_id]["status"] = "waiting"

        # 2. Reap expired leases (simulates crash cleanup).
        expired_ids = set(ctrl.reap_expired_leases(now))
        if expired_ids:
            still_running: list[_RunningPhase] = []
            for rp in running:
                if rp.lease.lease_id in expired_ids:
                    job_stats[rp.job.job_id]["rework_seconds"] += rp.wall_s
                    job_stats[rp.job.job_id]["status"] = "failed_lease_expired"
                    job_stats[rp.job.job_id]["finished_at"] = now
                else:
                    still_running.append(rp)
            running = still_running

        # 3. Admission with starvation protection (oldest waiting job past threshold reserves HOL).
        waiting.sort(key=lambda w: (w.enqueued_s, -w.job.priority, w.job.job_id))
        hol_pinned: _WaitingPhase | None = None
        if waiting and (now - waiting[0].enqueued_s) >= cfg.starvation_wait_s:
            hol_pinned = waiting[0]

        next_waiting: list[_WaitingPhase] = []
        hol_blocked_this_tick = False
        for wp in waiting:
            if hol_blocked_this_tick and wp is not hol_pinned:
                # Do not let dense new small jobs jump ahead of a starving heavy job.
                starvation_blocks += 1
                next_waiting.append(wp)
                continue

            # Pre-start information ONLY (actual_peak_mb is NOT passed).
            req = AdmissionRequest(
                job_id=wp.job.job_id,
                task_id=wp.job.task_id,
                tier=wp.job.tier,
                phase=wp.spec.phase,
                prestart_estimate_mb=wp.spec.prestart_estimate_mb,
                concurrency=wp.concurrency,
                arrival_s=wp.job.arrival_s,
                enqueued_s=wp.enqueued_s,
                priority=wp.job.priority,
                lease_ttl_s=cfg.lease_ttl_s,
            )
            pused = _parent_used()
            psi = 0.0 if pused < (cfg.parent_limit_mb - cfg.safety_margin_mb) else cfg.psi_threshold
            ok, lease, reason = ctrl.try_admit(req, now=now, parent_used_mb=pused, psi_full=psi)
            if ok and lease is not None:
                init_mb = wp.spec.initial_mb if wp.spec.initial_mb is not None else min(
                    wp.spec.actual_peak_mb, max(1.0, wp.spec.actual_peak_mb * 0.25)
                )
                ctrl.update_current(lease.lease_id, init_mb)
                rp = _RunningPhase(
                    job=wp.job,
                    phase_idx=wp.phase_idx,
                    spec=wp.spec,
                    lease=lease,
                    peak_observed_mb=init_mb,
                    retries=wp.retries,
                    concurrency=wp.concurrency,
                )
                running.append(rp)
                job_stats[wp.job.job_id]["wait_seconds"] += now - wp.enqueued_s
                job_stats[wp.job.job_id]["status"] = f"running:{wp.spec.phase}"
                last_activity = now
            elif reason == "redirect_exceeds_host_limit":
                job_stats[wp.job.job_id]["redirected"] = True
                job_stats[wp.job.job_id]["status"] = "redirected"
                job_stats[wp.job.job_id]["finished_at"] = now
                last_activity = now
            else:
                delayed_admissions += 1
                next_waiting.append(wp)
                if wp is hol_pinned:
                    hol_blocked_this_tick = True
        waiting = next_waiting

        # 4. Advance running phases by one tick.
        if not running:
            if arr_idx < len(pending_arrivals):
                now = max(now + cfg.tick_s, pending_arrivals[arr_idx].arrival_s)
            else:
                now += cfg.tick_s
            continue

        for rp in running:
            rp.wall_s += cfg.tick_s
            if rp.lease.frozen:
                continue
            rp.elapsed_s += cfg.tick_s
            frac = min(1.0, rp.elapsed_s / max(cfg.tick_s, rp.spec.duration_s))
            # Ramp smoothly toward actual_peak_mb during execution.
            init_mb = rp.spec.initial_mb if rp.spec.initial_mb is not None else rp.spec.actual_peak_mb * 0.25
            cur_mb = init_mb + (rp.spec.actual_peak_mb - init_mb) * frac
            ctrl.update_current(rp.lease.lease_id, cur_mb)
            rp.peak_observed_mb = max(rp.peak_observed_mb, cur_mb)
            js = job_stats[rp.job.job_id]
            js["run_seconds"] += cfg.tick_s
            js["peak_observed_mb"] = max(js["peak_observed_mb"], cur_mb)

        # 5. Evaluate parent cgroup usage and invariants.
        pused = _parent_used()
        ctrl.check_no_double_count(pused)
        eff = ctrl.effective_committed_mb(pused)
        peak_parent_used = max(peak_parent_used, pused)
        peak_effective_committed = max(peak_effective_committed, eff)

        # Handle optional single-victim freeze under high usage (does NOT release reservation).
        if pused > cfg.parent_limit_mb:
            overload_events += 1
            pressure_seconds += cfg.tick_s
            for rp in running:
                job_stats[rp.job.job_id]["pressure_events"] += 1
            if freeze_on_pressure and len(running) > 1:
                unfrozen = [r for r in running if not r.lease.frozen]
                if len(unfrozen) > 1:
                    victim = min(unfrozen, key=lambda r: (r.job.priority, -r.lease.current_mb))
                    ctrl.freeze(victim.lease.lease_id, parent_used_mb=pused)
            # Evict the single largest running phase on hard cgroup overload.
            victim = max(running, key=lambda r: (r.lease.current_mb, -r.job.priority))
            ctrl.record_peak(victim.job.task_id, victim.spec.phase, victim.peak_observed_mb)
            ctrl.release(victim.lease.lease_id, reason="cgroup_oom")
            running.remove(victim)
            js = job_stats[victim.job.job_id]
            js["rework_seconds"] += victim.wall_s
            if victim.retries < cfg.max_retries:
                next_conc = max(1, victim.concurrency // 2)
                waiting.append(
                    _WaitingPhase(
                        job=victim.job,
                        phase_idx=victim.phase_idx,
                        spec=victim.spec,
                        enqueued_s=now + cfg.tick_s,
                        retries=victim.retries + 1,
                        concurrency=next_conc,
                    )
                )
                js["status"] = "backoff_retry"
            else:
                js["status"] = "failed_oom"
                js["finished_at"] = now + cfg.tick_s
        elif pused >= cfg.parent_limit_mb - cfg.safety_margin_mb:
            pressure_seconds += cfg.tick_s
            for rp in running:
                job_stats[rp.job.job_id]["pressure_events"] += 1
        else:
            # Safe headroom restored: unfreeze any paused job.
            for rp in running:
                if rp.lease.frozen:
                    ctrl.unfreeze(rp.lease.lease_id)

        # 6. Process crashes, timeouts, and phase completions/handoffs.
        surviving: list[_RunningPhase] = []
        t_next = now + cfg.tick_s
        for rp in running:
            js = job_stats[rp.job.job_id]
            if rp.spec.crash_at_s is not None and not rp.did_crash and rp.retries == 0 and rp.elapsed_s >= rp.spec.crash_at_s:
                crashed_leases += 1
                ctrl.release(rp.lease.lease_id, reason="crash")
                js["rework_seconds"] += rp.wall_s
                if rp.retries < cfg.max_retries:
                    waiting.append(
                        _WaitingPhase(
                            job=rp.job,
                            phase_idx=rp.phase_idx,
                            spec=rp.spec,
                            enqueued_s=t_next,
                            retries=rp.retries + 1,
                            concurrency=max(1, rp.concurrency),
                        )
                    )
                    js["status"] = "crash_retry"
                else:
                    js["status"] = "failed_crash"
                    js["finished_at"] = t_next
                last_activity = t_next
                continue

            if rp.spec.timeout_s is not None and rp.wall_s >= rp.spec.timeout_s:
                timed_out_phases += 1
                ctrl.record_peak(rp.job.task_id, rp.spec.phase, rp.peak_observed_mb)
                ctrl.release(rp.lease.lease_id, reason="timeout")
                js["status"] = f"failed_timeout:{rp.spec.phase}"
                js["finished_at"] = t_next
                last_activity = t_next
                continue

            if rp.elapsed_s >= rp.spec.duration_s - 1e-9:
                ctrl.record_peak(rp.job.task_id, rp.spec.phase, rp.peak_observed_mb)
                js["phases_completed"].append(rp.spec.phase)
                next_idx = rp.phase_idx + 1
                if next_idx < len(rp.job.phases):
                    # Release compile lease and re-request admission for the next phase (e.g. Leck replay).
                    ctrl.release(rp.lease.lease_id, reason="handoff")
                    np = rp.job.phases[next_idx]
                    waiting.append(
                        _WaitingPhase(
                            job=rp.job,
                            phase_idx=next_idx,
                            spec=np,
                            enqueued_s=t_next,
                            retries=0,
                            concurrency=np.concurrency,
                        )
                    )
                    js["status"] = f"waiting:{np.phase}"
                else:
                    ctrl.release(rp.lease.lease_id, reason="completed")
                    js["status"] = "completed"
                    js["finished_at"] = t_next
                last_activity = t_next
                continue

            surviving.append(rp)
        running = surviving
        now = t_next

    # Any still-active leases past max_sim_time_s would be counted as leaked!
    leaked = ctrl.leaked_count()
    jobs_list = [job_stats[k] for k in sorted(job_stats)]
    waits = sorted(float(j["wait_seconds"]) for j in jobs_list)
    completed = sum(1 for j in jobs_list if j["status"] == "completed")
    redirected = sum(1 for j in jobs_list if j["redirected"])
    failed = sum(1 for j in jobs_list if str(j["status"]).startswith("failed"))
    rework_total = sum(float(j["rework_seconds"]) for j in jobs_list)
    horizon = max(1.0, last_activity)
    throughput_per_hour = round(completed * 3600.0 / horizon, 2)

    invariants_ok = (
        leaked == 0
        and ctrl.double_count_violations == 0
        and ctrl.freeze_release_violations == 0
    )
    return {
        "schema_version": schema.SCHEMA_VERSION,
        "mode": cfg.mode,
        "config": {
            "parent_limit_mb": cfg.parent_limit_mb,
            "safety_margin_mb": cfg.safety_margin_mb,
            "host_base_mb": cfg.host_base_mb,
            "history_maxlen": cfg.history_maxlen,
            "starvation_wait_s": cfg.starvation_wait_s,
            "floor_active": cfg.floor_active,
        },
        "host": {
            "peak_parent_used_mb": round(peak_parent_used, 2),
            "peak_effective_committed_mb": round(peak_effective_committed, 2),
            "parent_limit_mb": cfg.parent_limit_mb,
            "overload_events": overload_events,
            "pressure_seconds": round(pressure_seconds, 2),
            "rework_seconds": round(rework_total, 2),
            "max_wait_seconds": round(max(waits) if waits else 0.0, 2),
            "p95_wait_seconds": round(_percentile(waits, 0.95), 2),
            "completed_jobs": completed,
            "failed_jobs": failed,
            "redirected_jobs": redirected,
            "delayed_admissions": delayed_admissions,
            "starvation_blocks": starvation_blocks,
            "crashed_leases": crashed_leases,
            "timed_out_phases": timed_out_phases,
            "record_mode_would_block": ctrl.record_mode_would_block,
            "freeze_count": ctrl.freeze_count,
            "reaped_leases": ctrl.reaped_leases,
            "throughput_per_hour": throughput_per_hour,
            "horizon_seconds": round(horizon, 2),
            "leaked_leases": leaked,
            "double_count_violations": ctrl.double_count_violations,
            "freeze_release_violations": ctrl.freeze_release_violations,
            "invariants_ok": invariants_ok,
        },
        "jobs": jobs_list,
    }


def workload_from_metrics_records(
    records: Sequence[Mapping[str, Any]],
    *,
    tier_default_compile_mb: Mapping[str, float] | None = None,
    tier_default_replay_mb: Mapping[str, float] | None = None,
) -> list[JobSpec]:
    """Convert anonymized #11 metrics records into a simulator workload.

    Uses ONLY tier defaults as pre-start estimates; observed historical peaks
    from the trace are placed in `actual_peak_mb` (hidden from admission).
    """
    comp_defaults = dict(tier_default_compile_mb or {"standard": 4096.0, "large": 12288.0})
    rep_defaults = dict(tier_default_replay_mb or {"standard": 2048.0, "large": 8192.0})

    deduped, _, _ = metrics_report.deduplicate_by_job_id(records)
    parsed_ts = []
    for r in deduped:
        dt = metrics_report.parse_iso_utc(r.get("created_at") or r.get("started_at") or r.get("timestamp"))
        parsed_ts.append(dt.timestamp() if dt is not None else 0.0)
    t0 = min(parsed_ts) if parsed_ts else 0.0

    jobs: list[JobSpec] = []
    for r, ts in zip(deduped, parsed_ts):
        jid = str(r.get("job_id") or r.get("id") or f"trace-{len(jobs)}")
        tid = str(r.get("task_id") or "task-unknown")
        tier = str(r.get("tier") or "standard")
        arrival = max(0.0, ts - t0)
        c_est = comp_defaults.get(tier, 4096.0)
        r_est = rep_defaults.get(tier, 2048.0)

        c_actual = r.get("compile_peak_ram_mb")
        r_actual = r.get("replay_peak_ram_mb")
        if c_actual is None:
            c_actual = r.get("peak_ram_mb") or c_est
        if r_actual is None:
            r_actual = r_est

        c_dur = max(1.0, float(r.get("compile_seconds") or 4.0))
        r_dur = max(1.0, float(r.get("replay_seconds") or 2.0))
        phases = [
            PhaseSpec("compile", c_dur, c_est, float(c_actual)),
            PhaseSpec("formal_leck", r_dur, r_est, float(r_actual)),
        ]
        if r.get("shadow_replay_peak_ram_mb") is not None:
            phases.append(
                PhaseSpec("shadow_leck", 1.0, r_est * 0.5, float(r["shadow_replay_peak_ram_mb"]))
            )
        jobs.append(JobSpec(job_id=jid, task_id=tid, tier=tier, arrival_s=arrival, phases=tuple(phases)))
    return jobs


def scenario_compile_low_replay_spike() -> tuple[list[JobSpec], SimConfig]:
    """Compile phase stays small; formal Leck replay spikes on multiple jobs."""
    cfg = SimConfig(parent_limit_mb=16384.0, safety_margin_mb=1024.0, host_base_mb=1024.0)
    jobs = [
        JobSpec(
            job_id=f"job-spike-{i}",
            task_id=f"task-spike-{i % 2}",
            tier="standard",
            arrival_s=float(i),
            phases=(
                PhaseSpec("compile", 3.0, prestart_estimate_mb=2048.0, actual_peak_mb=1800.0),
                PhaseSpec("formal_leck", 4.0, prestart_estimate_mb=8192.0, actual_peak_mb=10000.0),
            ),
        )
        for i in range(4)
    ]
    return jobs, cfg


def scenario_heavy_plus_dense_small() -> tuple[list[JobSpec], SimConfig]:
    """One large-tier job arrives alongside dense small-tier jobs to test starvation."""
    cfg = SimConfig(
        parent_limit_mb=16384.0,
        safety_margin_mb=1024.0,
        host_base_mb=1024.0,
        starvation_wait_s=5.0,
    )
    jobs: list[JobSpec] = [
        JobSpec(
            job_id="job-small-00",
            task_id="task-s0",
            tier="standard",
            arrival_s=0.0,
            phases=(PhaseSpec("compile", 4.0, 4096.0, 3500.0),),
        ),
        JobSpec(
            job_id="job-heavy-01",
            task_id="task-heavy",
            tier="large",
            arrival_s=1.0,
            phases=(PhaseSpec("compile", 5.0, 12288.0, 11000.0),),
        ),
    ]
    for i in range(1, 12):
        jobs.append(
            JobSpec(
                job_id=f"job-small-{i:02d}",
                task_id=f"task-s{i}",
                tier="standard",
                arrival_s=float(i),
                phases=(PhaseSpec("compile", 4.0, 4096.0, 3500.0),),
            )
        )
    return jobs, cfg


def scenario_cross_tier_all_phases() -> tuple[list[JobSpec], SimConfig]:
    """Covers dep, compile, formal_leck, and shadow_leck across two tiers."""
    cfg = SimConfig(parent_limit_mb=24576.0, safety_margin_mb=2048.0, host_base_mb=1024.0)
    jobs = [
        JobSpec(
            job_id="job-large-full",
            task_id="task-l1",
            tier="large",
            arrival_s=0.0,
            phases=(
                PhaseSpec("dep", 2.0, 4096.0, 3000.0),
                PhaseSpec("compile", 5.0, 10240.0, 9500.0),
                PhaseSpec("formal_leck", 3.0, 6144.0, 5500.0),
                PhaseSpec("shadow_leck", 2.0, 4096.0, 3200.0),
            ),
        ),
        JobSpec(
            job_id="job-std-full",
            task_id="task-s1",
            tier="standard",
            arrival_s=1.0,
            phases=(
                PhaseSpec("dep", 1.0, 2048.0, 1500.0),
                PhaseSpec("compile", 4.0, 6144.0, 5000.0),
                PhaseSpec("formal_leck", 3.0, 8192.0, 7500.0),
                PhaseSpec("shadow_leck", 2.0, 4096.0, 3000.0),
            ),
        ),
    ]
    return jobs, cfg


def scenario_backoff_and_crash() -> tuple[list[JobSpec], SimConfig]:
    """Exercises unexpected spike, OOM backoff to 1j, worker crash, and timeout."""
    cfg = SimConfig(parent_limit_mb=16384.0, safety_margin_mb=1024.0, host_base_mb=1024.0, max_retries=2)
    jobs = [
        JobSpec(
            job_id="job-underest-1",
            task_id="task-under",
            tier="standard",
            arrival_s=0.0,
            phases=(PhaseSpec("compile", 4.0, 4096.0, 10000.0, concurrency=4),),
        ),
        JobSpec(
            job_id="job-underest-2",
            task_id="task-under-b",
            tier="standard",
            arrival_s=0.0,
            phases=(PhaseSpec("compile", 4.0, 4096.0, 10000.0, concurrency=4),),
        ),
        JobSpec(
            job_id="job-crash",
            task_id="task-crash",
            tier="standard",
            arrival_s=2.0,
            phases=(PhaseSpec("compile", 3.0, 2048.0, 1800.0, crash_at_s=1.0),),
        ),
        JobSpec(
            job_id="job-timeout",
            task_id="task-to",
            tier="standard",
            arrival_s=3.0,
            phases=(PhaseSpec("formal_leck", 20.0, 2048.0, 1500.0, timeout_s=3.0),),
        ),
    ]
    return jobs, cfg


SCENARIOS = {
    "compile_low_replay_spike": scenario_compile_low_replay_spike,
    "heavy_plus_dense_small": scenario_heavy_plus_dense_small,
    "cross_tier_all_phases": scenario_cross_tier_all_phases,
    "backoff_and_crash": scenario_backoff_and_crash,
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=["all", *sorted(SCENARIOS)], default="all")
    parser.add_argument("--trace", type=Path, nargs="*", default=None)
    parser.add_argument("--mode", choices=VALID_MODES, default="enforce")
    parser.add_argument("--parent-limit-mb", type=float, default=None)
    parser.add_argument("--freeze-on-pressure", action="store_true")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)

    results: dict[str, Any] = {}
    if args.trace:
        raw = metrics_report.load_records_from_files(args.trace)
        jobs = workload_from_metrics_records(raw)
        cfg = SimConfig(
            mode=args.mode,
            parent_limit_mb=args.parent_limit_mb or 32768.0,
        )
        results["trace"] = run_simulation(jobs, cfg, freeze_on_pressure=args.freeze_on_pressure)
    else:
        names = sorted(SCENARIOS) if args.scenario == "all" else [args.scenario]
        for name in names:
            jobs, cfg = SCENARIOS[name]()
            cfg = SimConfig(
                parent_limit_mb=args.parent_limit_mb or cfg.parent_limit_mb,
                safety_margin_mb=cfg.safety_margin_mb,
                host_base_mb=cfg.host_base_mb,
                psi_threshold=cfg.psi_threshold,
                mode=args.mode,
                history_maxlen=cfg.history_maxlen,
                starvation_wait_s=cfg.starvation_wait_s,
                floor_active=cfg.floor_active,
                tick_s=cfg.tick_s,
                max_retries=cfg.max_retries,
                lease_ttl_s=cfg.lease_ttl_s,
                max_sim_time_s=cfg.max_sim_time_s,
            )
            results[name] = run_simulation(jobs, cfg, freeze_on_pressure=args.freeze_on_pressure)

    if args.out is not None:
        schema.write_json_atomic(args.out, results)
    print(json.dumps(results, indent=2))
    all_ok = all(r["host"]["invariants_ok"] for r in results.values())
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
