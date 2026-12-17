# Controlled Canary, Rollback Handbook & Decision Record (#20)

This handbook governs staged rollout of the `goldbach-ci` memory observability, admission, cooldown, and optional freeze/reclaim changes implemented across four stacked PRs:

| Stage | `goldbach-ci` PR | Feature / Flag | Default |
|---|---|---|---|
| 0 | [#164](https://github.com/Goldbach-Proofs/goldbach-ci/pull/164) | Cgroup v2 telemetry, failure taxonomy, task-level peak hysteresis, single-victim backoff | Telemetry on; `single_victim_backoff=true`; `-M` / `Elab.async` / `MIMALLOC_PURGE_DELAY` unset |
| 1 | [#165](https://github.com/Goldbach-Proofs/goldbach-ci/pull/165) | Cross-worker `HostMemoryBudget` (`off` / `record` / `enforce`) | `host_budget_mode = "off"` |
| 2 | [#166](https://github.com/Goldbach-Proofs/goldbach-ci/pull/166) | Repeat single-process OOM cooldown + strictly same-tier high-RAM redirect + optional tier `-M` | `oom_cooldown.enabled = false` |
| 3 | [#167](https://github.com/Goldbach-Proofs/goldbach-ci/pull/167) | Opt-in bounded cgroup v2 `CgroupFreezeArbiter` (freeze + chunked `memory.reclaim` + watchdog) | `freeze_arbiter_enabled = false` |

## 1. Pre-flight Invariants (Must Never Be Violated)

1. **No raw-submission rewriting**: CI always compiles and replays author code as submitted.
2. **Strict tier isolation**: `standard` jobs must **never** automatically escalate to `grh`, even on repeated OOM. PR #166 enforces strictly same-tier redirection (`workers.tier = ?`).
3. **No global sysctl mutations**: Never alter host `vm.swappiness` in production without a dedicated single-host experiment and exit trap restoration.
4. **No new swap backend in the initial rollout**: Custom user-space swap (`ublk`, block-size/dedup/delta experiments) remains strictly out of the first pilot.
5. **Conservative `lean -M` floor**: Empirically on Lean 4.36.0, `-M` checks process `VmRSS` *including* shared read-only Mathlib `.olean` mappings (~6.2–6.8 GiB `RssFile`). Setting `-M 4096` aborts immediately during `import Mathlib` (`SIGABRT`, `lean::memory_exception`). Any `-M` candidate for Mathlib-importing tiers must be `>= 12288 MiB` (recommended starting candidate: `standard >= 32768`, `grh >= 49152`), always keeping cgroup hard limits and thrash watch active.

## 2. Staged Canary Procedure

### Phase 0 — Baseline & Telemetry (PR #164, 24–48 h)
- Merge & deploy PR #164 to one canary worker host (keeping all other flags off).
- Verify `JobMetrics` records now populate `compile_peak_*`, `replay_peak_*`, `peak_anon_mb`, `peak_file_mb`, `pswpin_delta`, `pswpout_delta`, `refault_anon_delta`, `refault_file_delta`, `psi_full_delta_us`, `memory_events_delta`, `failure_category`, and `confirmed_single_oom`.
- Confirm zero regressions on accepted proofs and verify `unknown_termination` vs `cgroup_oom` separation.

### Phase 1 — Host Memory Budget in `record` Mode (PR #165, 24–48 h)
- Set on canary workers sharing the same parent slice (e.g. `goldbach-ci-workers.slice`):
  ```toml
  host_budget_mode = "record"
  host_budget_state_path = "/run/lock/goldbach-ci-host-budget.json"
  host_budget_headroom_mb = 4096
  host_budget_shadow_max_ratio = 0.65
  ```
- Inspect `[BUDGET-RECORD]` log lines. Verify inactive `.olean` page cache is not causing false denies (`parent_used_mb` uses `current - inactive_file`) and `shadow` yields whenever a formal waiter is present.

### Phase 2 — Host Memory Budget in `enforce` Mode (PR #165, 48–72 h)
- Flip `host_budget_mode = "enforce"` on the canary host (or via `CI_WORKER_HOST_BUDGET_MODE=enforce`).
- Compare against Phase 0/1 baseline:
  - Parent slice peak RAM (`anon` and `current - inactive_file`)
  - `zram_used > 10 GiB` and `> 30 GiB` sample share (pre-pilot 6 h baseline on the primary production host: `22.5%` and `5.1%`, max `100.9 GiB`)
  - `psi_full_delta_us`
  - Recompile seconds wasted after sibling OOM
  - `replay_timeout` count (verifying `budget_wait_ms` does not consume `replay_timeout_s`)
  - Max and p95 `budget_wait_ms`, throughput (accepted jobs / hour)

### Phase 3 — Repeat Single-Process OOM Cooldown (PR #166, 48 h)
- Enable on master with conservative thresholds:
  ```toml
  [oom_cooldown]
  enabled = true
  exact_threshold = 2
  exact_cooldown_base_s = 900
  exact_cooldown_max_s = 14400
  submitter_soft_threshold = 3
  submitter_soft_cooldown_s = 300
  max_redirects = 2
  redirect_min_free_mb = 16384
  ```
- Confirm only `confirmed_single_oom = true` increments state (`GET /api/admin/v1/oom-cooldowns`), other submitters on the same task remain unblocked, and `standard` jobs never lease on `grh` workers.

### Phase 4 — Optional Targeted Freeze/Reclaim (PR #167, opt-in only)
- Only consider enabling `freeze_arbiter_enabled = true` on a dedicated non-primary canary host **if** Phase 2 + Phase 3 leave unacceptable ZRAM thrashing under multi-worker contention.
- Keep `freeze_arbiter_max_concurrent = 1`, `freeze_arbiter_max_freeze_s = 120.0`, `freeze_arbiter_max_freeze_count = 3`, `freeze_arbiter_max_reclaim_anon_ratio = 0.80` (hard ceiling `0.85` to prevent kernel reclaim spin).

## 3. Stop Conditions (Immediate Rollback Triggers)

Abort and roll back the active phase if **any** of the following occurs:
1. Any false rejection (`REJECTED`) of a previously accepted proof attributable to `-M`, `HostMemoryBudget`, or `FreezeArbiter`.
2. Any cross-tier escalation (`standard` job leased by a `grh` worker).
3. Any `cgroup_oom` or freeze targeting a parent slice, system service, or worker daemon.
4. `budget_wait_ms` p95 exceeds `15 min` while the parent slice is `< 60%` utilized (excluding starvation-guard yield to an aged large job).
5. `HostMemoryBudget` enters `degraded` mode persistently for `> 5 min`.
6. Throughput (accepted jobs / hour) drops `> 20%` with no corresponding drop in host ZRAM/PSI pressure over a 24 h window.

## 4. One-Switch Rollback Commands & Drill

| Component | Instant Disable / Rollback | Verification |
|---|---|---|
| Freeze arbiter | `CI_WORKER_FREEZE_ARBITER_ENABLED=0` (or `arb.disable_and_recover()`), restart worker; manually verify any stuck cgroup: `find /sys/fs/cgroup/goldbach-ci-workers.slice -name cgroup.freeze -exec sh -c 'echo 0 > "$1"' _ {} \;` | `grep -rn "frozen 1" /sys/fs/cgroup/goldbach-ci-workers.slice` returns empty |
| OOM cooldown | Set `[oom_cooldown] enabled = false`, restart/reload master; clear state via `DELETE /api/admin/v1/oom-cooldowns` (with admin token) | `GET /api/admin/v1/oom-cooldowns` returns `enabled: false`; previously deferred queued jobs lease immediately |
| Lean `-M` | Unset `CI_WORKER_LEAN_MEMORY_MB` and clear `[oom_cooldown].tier_lean_memory_mb` | Next `[PHASE]` compile command contains no `-M` |
| Host budget | Set `CI_WORKER_HOST_BUDGET_MODE=off` (or `record`), restart worker; optionally remove `/run/lock/goldbach-ci-host-budget.json{,.lock}` | No `[BUDGET]` wait lines; workers return to independent local scheduling |
| Single-victim backoff / PR #164 | Revert PR #164 or redeploy prior image/wheel `v4.6.2` | `uv run pytest` passes; metrics return to v4.6.2 schema |

## 5. Rollback Drill & Decision Record (2026-12-18)

### Verified in Isolated Environments (Pass)
- **PR #164–#167 automated checks** on isolated Linux 7.0.0 worker host (Python 3.14.10, `ruff 0.17.6`, `pytest 9.2.0`):
  - `uv run ruff check src tests tools`: 0 errors.
  - `uv run pytest` (excluding 2 pre-existing non-root host-environment tests on base `8cf2f0d`): **322 passed** (including real `multiprocessing` spawn cross-tier last-slot race, `off`/`record`/`enforce`/degraded fallback, cooldown restart persistence, `enabled=false` immediate resume, manual `clear_oom_cooldown`, strict same-tier redirect, and `FreezeArbiter.disable_and_recover()`).
- **Live Linux cgroup v2 freeze/reclaim/thaw/cleanup drill** (isolated transient `.service` under a temporary nested slice, 256 MiB anonymous buffer, zero global sysctl changes):
  - Parent slice rejected (`cannot_target_parent_slice`).
  - `freeze` confirmed `cgroup.events` `frozen 1`.
  - Chunked `memory.reclaim` requested `200.0 MiB` (`<= 0.80 * 259.5 MiB`), reclaimed **`200.3 MiB`** in 2 chunks (`0.469 s`), `anon` dropped `259.5 -> 59.2 MiB`, `swap` `0.0 -> 200.3 MiB` (`pswpout = 51,258`, `psi_full_delta_us = 0`).
  - `unfreeze` completed in **`0.4 ms`** (`frozen 0`); SHA-256 checksum of the 256 MiB buffer verified bit-exact before and after.
  - Temporary unit and slice stopped and removed cleanly.

### Pending / Blocked on Primary Production Host (`Status: Awaiting Maintainer`)
- **Primary production CI host (`v4.6.2` master + workers)**: Direct SSH access is **not** available from this execution environment (only read-only/admin API via reverse tunnel).
- **`Goldbach-Proofs/goldbach-ci` `main`**: Protected (`enforce_admins = true`); PRs #164–#167 are open for review and merge.
- **Decision**:
  - **Approved for merge & Phase 0/1 staging**: PR #164 (telemetry + single-victim backoff) and PR #165 (`host_budget_mode = "record"`).
  - **Hold for Phase 2/3 after 24–48 h Phase 1 data**: `host_budget_mode = "enforce"` and `oom_cooldown.enabled = true`.
  - **Keep disabled by default**: `freeze_arbiter_enabled = false` (PR #167) and `-M` (unset until Phase 0 telemetry confirms per-tier RSS margins above the ~6.8 GiB Mathlib shared mapping floor).
