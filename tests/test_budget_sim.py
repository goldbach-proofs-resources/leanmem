"""Tests for cross-tier host memory budget and fairness simulator (#17)."""

from __future__ import annotations

import pathlib
import sys
import threading
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from leanmem_pkg import budget_sim, metrics_report  # noqa: E402


class TestBudgetControllerInvariants(unittest.TestCase):
    def test_mutual_exclusion_on_last_slot_multithreaded(self) -> None:
        # Limit 10000, base 1000, margin 1000 -> 8000 usable. Two 5000 requests compete: only 1 may win.
        cfg = budget_sim.SimConfig(parent_limit_mb=10000.0, safety_margin_mb=1000.0, host_base_mb=1000.0)
        ctrl = budget_sim.HostBudgetController(cfg)
        barrier = threading.Barrier(6)
        winners = []
        lock = threading.Lock()

        def worker(idx: int) -> None:
            req = budget_sim.AdmissionRequest(
                job_id=f"j-{idx}",
                task_id=f"t-{idx}",
                tier="standard" if idx % 2 == 0 else "large",
                phase="compile" if idx % 2 == 0 else "formal_leck",
                prestart_estimate_mb=5000.0,
            )
            barrier.wait()
            ok, lease, _ = ctrl.try_admit(req, now=0.0, parent_used_mb=1000.0)
            if ok and lease is not None:
                with lock:
                    winners.append(lease.lease_id)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(winners), 1)
        self.assertEqual(ctrl.leaked_count(), 1)
        ctrl.release(winners[0])
        self.assertEqual(ctrl.leaked_count(), 0)

    def test_no_double_counting_between_parent_used_and_remaining_reserve(self) -> None:
        cfg = budget_sim.SimConfig(parent_limit_mb=16000.0, safety_margin_mb=1000.0, host_base_mb=1000.0)
        ctrl = budget_sim.HostBudgetController(cfg)
        req = budget_sim.AdmissionRequest("j1", "t1", "standard", "compile", prestart_estimate_mb=6000.0)
        ok, lease, _ = ctrl.try_admit(req, now=0.0, parent_used_mb=1000.0)
        self.assertTrue(ok and lease is not None)
        # Immediately after admit, current=0 -> remaining=6000 -> effective = 1000 + 6000 = 7000.
        self.assertEqual(ctrl.effective_committed_mb(1000.0), 7000.0)
        # Process ramps to 4000 MB -> parent_used=5000, remaining=max(0, 6000-4000)=2000 -> STILL 7000 (not 11000!).
        ctrl.update_current(lease.lease_id, 4000.0)
        self.assertEqual(ctrl.effective_committed_mb(5000.0), 7000.0)
        self.assertTrue(ctrl.check_no_double_count(5000.0))
        # Process exceeds estimate at 7500 MB -> parent_used=8500, remaining=0 -> effective=8500.
        ctrl.update_current(lease.lease_id, 7500.0)
        self.assertEqual(ctrl.remaining_reserve_mb(), 0.0)
        self.assertEqual(ctrl.effective_committed_mb(8500.0), 8500.0)
        self.assertTrue(ctrl.check_no_double_count(8500.0))

    def test_freeze_does_not_release_reservation(self) -> None:
        cfg = budget_sim.SimConfig(parent_limit_mb=12000.0, safety_margin_mb=1000.0, host_base_mb=1000.0)
        ctrl = budget_sim.HostBudgetController(cfg)
        req = budget_sim.AdmissionRequest("j1", "t1", "standard", "compile", prestart_estimate_mb=7000.0)
        ok, lease, _ = ctrl.try_admit(req, now=0.0, parent_used_mb=1000.0)
        self.assertTrue(ok and lease is not None)
        ctrl.update_current(lease.lease_id, 3000.0)
        before = ctrl.effective_committed_mb(4000.0)
        self.assertTrue(ctrl.freeze(lease.lease_id, parent_used_mb=4000.0))
        self.assertEqual(ctrl.effective_committed_mb(4000.0), before)
        self.assertEqual(ctrl.leaked_count(), 1)
        # Second 6000 MB job MUST still be rejected because frozen job kept its reservation.
        req2 = budget_sim.AdmissionRequest("j2", "t2", "standard", "compile", prestart_estimate_mb=6000.0)
        ok2, _, _ = ctrl.try_admit(req2, now=1.0, parent_used_mb=4000.0)
        self.assertFalse(ok2)
        self.assertEqual(ctrl.freeze_release_violations, 0)

    def test_zero_leak_on_handoff_replay_and_expiry(self) -> None:
        cfg = budget_sim.SimConfig(parent_limit_mb=10000.0, safety_margin_mb=1000.0, host_base_mb=1000.0)
        ctrl = budget_sim.HostBudgetController(cfg)
        r1 = budget_sim.AdmissionRequest("j1", "t1", "standard", "compile", prestart_estimate_mb=2000.0, lease_ttl_s=10.0)
        ok, l1, _ = ctrl.try_admit(r1, now=0.0, parent_used_mb=1000.0)
        self.assertTrue(ok and l1 is not None)
        # Handoff to an oversized replay that fails admission must still release l1.
        r_big = budget_sim.AdmissionRequest("j1", "t1", "standard", "formal_leck", prestart_estimate_mb=15000.0)
        ok2, l2, reason = ctrl.handoff(l1.lease_id, r_big, now=5.0, parent_used_after_old_mb=1000.0)
        self.assertFalse(ok2)
        self.assertIsNone(l2)
        self.assertEqual(reason, "redirect_exceeds_host_limit")
        self.assertEqual(ctrl.leaked_count(), 0)
        # Replayed duplicate release is a harmless no-op.
        self.assertFalse(ctrl.release(l1.lease_id))
        self.assertEqual(ctrl.leaked_count(), 0)

        # Lease expiry reaps orphaned crash leases.
        ok3, l3, _ = ctrl.try_admit(r1, now=10.0, parent_used_mb=1000.0)
        self.assertTrue(ok3 and l3 is not None)
        reaped = ctrl.reap_expired_leases(now=25.0)
        self.assertEqual(reaped, [l3.lease_id])
        self.assertEqual(ctrl.leaked_count(), 0)

    def test_recent_peaks_retained_across_backoff_with_maxlen_ge_8(self) -> None:
        with self.assertRaises(ValueError):
            budget_sim.HostBudgetController(budget_sim.SimConfig(history_maxlen=4))

        ctrl = budget_sim.HostBudgetController(budget_sim.SimConfig(history_maxlen=8))
        for val in (1000, 2000, 3000, 4000, 5000, 6000, 7000, 8000, 9000):
            ctrl.record_peak("task-x", "compile", float(val))
        hist = ctrl.get_recent_peaks("task-x", "compile")
        self.assertEqual(len(hist), 8)
        self.assertEqual(hist[0], 2000.0)
        self.assertEqual(hist[-1], 9000.0)
        # Downgrading to 1j retains recent_peaks for pre-start estimate.
        req_1j = budget_sim.AdmissionRequest("j-retry", "task-x", "standard", "compile", prestart_estimate_mb=2000.0, concurrency=1)
        self.assertEqual(ctrl.effective_estimate_mb(req_1j), 9000.0)

    def test_floor_of_one_allows_single_job_under_tight_margin(self) -> None:
        cfg = budget_sim.SimConfig(parent_limit_mb=10000.0, safety_margin_mb=3000.0, host_base_mb=1000.0, floor_active=1)
        ctrl = budget_sim.HostBudgetController(cfg)
        # 1000 + 8000 + 3000 > 10000, yet alone 1000 + 8000 <= 10000 -> admitted via floor of 1.
        req = budget_sim.AdmissionRequest("j1", "t1", "large", "compile", prestart_estimate_mb=8000.0)
        ok, lease, reason = ctrl.try_admit(req, now=0.0, parent_used_mb=1000.0)
        self.assertTrue(ok and lease is not None)
        self.assertEqual(reason, "admitted_floor_of_one")


class TestBudgetSimScenarios(unittest.TestCase):
    def test_all_builtin_scenarios_preserve_invariants(self) -> None:
        for name, factory in budget_sim.SCENARIOS.items():
            with self.subTest(scenario=name):
                jobs, cfg = factory()
                res = budget_sim.run_simulation(jobs, cfg, freeze_on_pressure=True)
                self.assertTrue(res["host"]["invariants_ok"], res["host"])
                self.assertEqual(res["host"]["leaked_leases"], 0)
                self.assertEqual(res["host"]["double_count_violations"], 0)
                self.assertEqual(res["host"]["freeze_release_violations"], 0)

    def test_heavy_job_not_starved_by_dense_small_arrivals(self) -> None:
        jobs, cfg = budget_sim.scenario_heavy_plus_dense_small()
        res = budget_sim.run_simulation(jobs, cfg)
        self.assertTrue(res["host"]["invariants_ok"])
        self.assertEqual(res["host"]["completed_jobs"], len(jobs))
        by_id = {j["job_id"]: j for j in res["jobs"]}
        self.assertEqual(by_id["job-heavy-01"]["status"], "completed")
        self.assertGreater(res["host"]["starvation_blocks"], 0)

    def test_accepts_anonymized_metrics_trace(self) -> None:
        fix = REPO_ROOT / "tests" / "fixtures" / "metrics"
        raw = metrics_report.load_records_from_files(sorted(fix.glob("*.json")))
        jobs = budget_sim.workload_from_metrics_records(raw)
        self.assertGreaterEqual(len(jobs), 5)
        res = budget_sim.run_simulation(jobs, budget_sim.SimConfig(parent_limit_mb=32768.0))
        self.assertTrue(res["host"]["invariants_ok"])
        self.assertEqual(res["host"]["leaked_leases"], 0)


if __name__ == "__main__":
    unittest.main()
