# Anonymized Live-Case Preservation, Ablation & Kernel Residency Study (2026-12)

Covers issues `#19` (sample preservation & reproduction), `#10` (declaration-level profiling & flag ablations), `#16` (deep single-lemma residency dissection), `#7` (empty-imports baseline), and `#11` (live job metrics window).

> **Privacy note**: All raw `.tar.gz` submission bundles, OSS object keys, external `.olean` dependencies, and raw logs remain strictly in an access-restricted directory (`chmod 700`) on the isolated benchmark host, tagged with a 14-day retention date (`2027-01-01`). Only anonymized metrics, structural counts, and sanitized profiler/allocator aggregates are recorded here.

---

## 1. Environment & Preservation Summary (`#19`)

- **Toolchain**: Lean `4.36.0` (`x86_64-unknown-linux-gnu`, commit `611c117bfaf7b7ae1cfcf246ce6fba31e8f509e9`, Release), linked with `mimalloc v3.4.5` (defaults: `purge_delay=1000`, `purge_decommits=1`, `arena_eager_commit=2`, `arena_reserve=1 GiB`, `retry_on_oom=400`).
- **Isolated host**: Linux `7.0.0`, cgroup v2 (`MemoryAccounting=yes`, `MemorySwapMax=0M` for pure-RAM ablations), shared read-only Mathlib `.olean` base snapshot.
- **Preserved bundles**: **12 / 12** archived bundles downloaded from object storage with verified HTTP `200`, matching SHA-256 checksum, and intact `tar.gz` (`grh_ext = False` on all 12 despite routing onto the `grh` tier under `route_all_to_grh = true`).

| Anon Case | Family | Bundles Archived | Files (Target) | Target Bytes | External `.olean` Deps | Structural Summary | Reproduction Status |
|---|---|---:|---:|---:|---:|---|---|
| **Case A** | Single-lemma `decide +kernel` | 4 (1f/5f/12f variants) | 12 (21 L target) | 1,032 B | 95 (95/95 fetched, 529 MiB) | 1 lemma, `maxHeartbeats 150000000`, `maxRecDepth 8192`, 1 `decide +kernel` | **Reproduced to completion (`rc=0`)** at 96 GiB RAM (5 variants incl. profiler) |
| **Case B** | Single-theorem `decide +kernel` | 1 | 1 (31 L) | 1,241 B | 0 | 1 theorem, `maxHeartbeats 20000000`, `maxRecDepth 200000`, 1 `decide +kernel` | **Reproduced OOM & `-M` abort** at 8 GiB RAM (7 variants) |
| **Case C** | Single-file many-theorem cert | 1 | 128 (1,029 L target) | 98,457 B | 0 (10 in-sub deps built) | 963 tiny theorems in 1 file with compressed `Name` literals | **Reproduced & ablated** at 64 GiB (180 s) & 32 GiB (`-j1`, 60 s) |
| **Case D** | Single-file chunked Fermat witness | 1 | 1 (952 L) | 60,460 B | 0 | `maxHeartbeats 0`; already chunked `b0, b1, ...` inside 1 file | **Reproduced & ablated** at 32 GiB (240 s) |
| **Case E** | Multi-file heavy `decide` (accepted) | 1 | 5 | 8.8 KB target | 6 (6/6 fetched, 2.5 MiB) | 8 `decide`, 8 `maxHeartbeats`; originally accepted at `peak=14.0 GiB` | **Reproduced** (2/4 child mods `rc=0`, 2 hit 240 s cap; 4-mod sum `13.62 GiB` anon ≈ `14.0 GiB` prod peak) |
| **Case F** | 128-file multi-`decide` | 1 | 128 (130 KB entry) | 5.7 MB bundle | 0 | 1 root leaf (`116.7 KB`) + 127 dependents; 550 `decide` | **Reproduced leaf** (45 s cap; `463.7 MiB` default / `433.5 MiB` `noasync` — CPU-bound, not RAM-bound) |
| **Case G** | 128-file large ext-dep family | 3 | 127–128 (1,978 L) | 4.8–5.1 MB | 436–965 | 186–1,740 `decide` per file, 145 `maxHeartbeats` | Preserved & verified (ext `.olean` deps omitted to stay bounded; tracked in private manifest) |

> **Key observation**: Neither Case A (`maxHeartbeats 150000000`) nor Case B (`maxHeartbeats 20000000`) uses `set_option maxHeartbeats 0`. Small source files (`1,032–1,241 B`) and tiny `.olean` outputs (`10,112 B`) can still consume `> 60 GiB` anonymous RAM in a single `decide +kernel` invocation.

---

## 2. Two Regimes for `-DElab.async=false` & `MIMALLOC_PURGE_DELAY=0` (`#10`)

### 2.1 Case A (1 lemma, 1 `decide +kernel`, 96 GiB cap, `swap=0`, completes `rc=0`)

| Variant | Exit | Wall (s) | Cgroup `max_anon` (MiB) | Cgroup `mem_peak` (MiB) | `peak_rss` (GiB) | `mimalloc` Peak Commit (GiB) | `mimalloc` Purged (GiB) | `.olean` (B) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Empty imports baseline (`#7`) | 0 | 3.92 | 294.0 | 518.3 | 6.8 | 0.29 | 0.009 | 2,440 |
| Default | 0 | 297.13 | 64,080.1 | 64,416.1 | 69.0 | 10.2 | 3.3 | 10,112 |
| `-DElab.async=false` | 0 | 295.45 | 64,080.1 | 64,417.7 | 69.0 | 10.2 | 3.3 | 10,112 |
| `MIMALLOC_PURGE_DELAY=0` | 0 | 314.69 | 64,077.6 | 65,998.6 | 69.0 | 10.2 | 16.9 | 10,112 |
| `-Dprofiler=true -Dprofiler.threshold=100` | 0 | 293.41 | 64,044.6 | 64,386.3 | 69.0 | 10.2 | 1.1 | 10,112 |

### 2.2 Case B (1 theorem, 1 `decide +kernel`, 8 GiB cap, `swap=0`)

| Variant | Exit | Wall (s) | Cgroup `max_anon` (MiB) | Cgroup `mem_peak` (MiB) | Notes |
|---|---:|---:|---:|---:|---|
| Empty imports baseline (`#7`) | 0 | 3.92 | 281.9 | 499.0 | `olean = 1,136 B` |
| Default | -9 | 36.05 | 7,953.7 | 8,191.5 | Hit `MemoryMax` (`mem_max_ev=1`) |
| `-DElab.async=false` | -9 | 35.43 | 7,954.1 | 8,191.1 | **0% reduction** |
| `MIMALLOC_PURGE_DELAY=0` | -9 | 52.53 | 7,931.3 | 8,192.0 | **+45.7% slower**, still OOMs |
| `-M 4096` | -6 | 2.61 | 178.4 | 402.2 | `SIGABRT`: `lean::memory_exception` during `import Mathlib` |
| `-M 8192` | -6 | 13.76 | 1,791.8 | 2,004.3 | `SIGABRT`: `lean::memory_exception` (counts ~6.24 GiB shared `RssFile`) |

> **`lean -M` caveat**: Lean 4.36.0 checks process `VmRSS` *including* shared read-only Mathlib `.olean` mappings (~6.2–6.8 GiB `RssFile`), and raises `SIGABRT` (`rc=-6`), skipping `atexit` (`MIMALLOC_SHOW_STATS=1` is not emitted on `SIGABRT`). Setting `-M 4096` aborts before leaving `import Mathlib`.

### 2.3 Case C (963 theorems in 1 file) & Case D (many chunk theorems in 1 file)

| Case & Variant | Cap (GiB) | Timeout (s) | Exit | Wall (s) | Cgroup `max_anon` (MiB) | Cgroup `mem_peak` (MiB) | Ratio vs Default |
|---|---:|---:|---:|---:|---:|---:|---:|
| Case C empty imports | 16 | 60 | 0 | 0.30 | 26.4 | 41.6 | — |
| Case C default | 64 | 180 | -9 (to) | 180.08 | 11,088.8 | 11,417.3 | 1.00× |
| Case C `-DElab.async=false` | 64 | 180 | -9 (to) | 180.09 | **760.4** | **794.6** | **14.6× lower (-93.1%)** |
| Case C `MIMALLOC_PURGE_DELAY=0` | 64 | 180 | -9 (to) | 180.03 | 9,658.5 | 9,780.4 | 1.15× lower (-12.9%) |
| Case C `-j1` (default async) | 32 | 60 | -9 (to) | 60.08 | 4,249.2 | 4,497.0 | 1.00× |
| Case C `-j1 -DElab.async=false` | 32 | 60 | -9 (to) | 60.07 | **715.9** | **745.1** | **5.9× lower (-83.2%)** |
| Case D empty imports | 16 | 60 | 0 | 3.82 | 281.9 | 499.2 | — |
| Case D default | 32 | 240 | -9 (to) | 240.11 | 13,924.5 | 14,228.7 | 1.00× |
| Case D `-DElab.async=false` | 32 | 240 | -9 (to) | 240.05 | **2,900.2** | **3,125.2** | **4.8× lower (-79.2%)** |
| Case D `MIMALLOC_PURGE_DELAY=0` | 32 | 240 | -9 (to) | 240.09 | 12,492.2 | 12,818.8 | 1.11× lower (-10.3%) |

> **Caveat**: All non-empty Case C and Case D runs hit their fixed wall-clock cap (180 s / 60 s / 240 s), so these ratios measure anonymous RAM residency at matched wall-clock elapsed time rather than total completed-file peak. Note also that Case C's `180 s` default stdout/stderr capture shared a temp log file with an earlier Case B run (fixed in the harness before Case A/C-60s/D); its cgroup `max_anon_mib` and `wall_s` measurements are unaffected. Even at `-j1`, disabling `Elab.async` cuts Case C `anon` by **5.9×**, showing the growth comes from `Elab.async` retaining parallel elaboration/kernel task state across declarations, not solely extra worker threads.

### 2.4 Case E (5-file multi-`decide`, originally accepted) & Case F (128-file timeout control)

| Case & Module | Cap (GiB) | Timeout (s) | Exit | Wall (s) | Cgroup `max_anon` (MiB) | Cgroup `mem_peak` (MiB) | Notes |
|---|---:|---:|---:|---:|---:|---:|---|
| Case E child 1 | 32 | 240 | 0 | 47.18 | 1,029.8 | 1,245.9 | `peak_rss=7.3 GiB`, `mimalloc_commit=1.0 GiB`, `olean=17,360 B` |
| Case E child 2 | 32 | 240 | 0 | 36.64 | 887.6 | 1,104.0 | `peak_rss=7.1 GiB`, `mimalloc_commit=907.4 MiB`, `olean=24,912 B` |
| Case E child 3 | 32 | 240 | -9 (to) | 240.11 | 5,273.8 | 5,537.5 | Hit 240 s cap (not OOM) |
| Case E child 4 | 32 | 240 | -9 (to) | 240.11 | 6,757.2 | 6,996.3 | Hit 240 s cap (not OOM) |
| Case F empty imports | 16 | 60 | 0 | 3.82 | 277.4 | 497.2 | `olean=5,128 B` |
| Case F root leaf default | 32 | 45 | -9 (to) | 45.10 | 463.7 | 696.4 | CPU-bound (`< 0.5 GiB` anon) |
| Case F root leaf `-DElab.async=false` | 32 | 45 | -9 (to) | 45.11 | 433.5 | 669.4 | CPU-bound (`-6.5%` anon) |

> **Key observation**: Case E's four parallel child modules sum to **`13,948.4 MiB` (`13.62 GiB`) `anon`** (`14,883.7 MiB` `mem_peak`), closely matching production's `14,352.3 MiB` (`14.02 GiB`) peak under concurrent compilation. By contrast, Case F stays below **`0.5 GiB` `anon`** while burning CPU — confirming `#18`'s warning that wall-clock timeouts must never be assumed to be memory-induced without cgroup evidence.

---

## 3. Deep Residency Dissection of Case A (`#16`)

### 3.1 Compiler Phase Breakdown (`-Dprofiler=true`, total Lean elapsed `289.682 s`)

| Phase | Cumulative Time | Share |
|---|---:|---:|
| **`type checking`** | **`286 s`** | **`98.7%`** |
| `import` | 2.95 s | 1.0% |
| `interpretation` | 346 ms | 0.12% |
| `initialization` | 43.4 ms | 0.015% |
| `elaboration` | 3.56 ms | 0.001% |
| `.olean serialization` | 2.14 ms | 0.0007% |
| `process pre-definitions` | 1.75 ms | 0.0006% |
| `linting` | 1.09 ms | 0.0004% |
| `typeclass inference` | 0.981 ms | 0.0003% |
| `tactic execution` | 0.423 ms | 0.0001% |
| `parsing` | 0.462 ms | 0.0002% |

### 3.2 Kernel vs `mimalloc` Memory Discrepancy (`/proc/<pid>/smaps` + `MIMALLOC_SHOW_STATS=1`)

At peak, Case A reaches **`64,080.1 MiB` (`62.58 GiB`)** cgroup `anon` + **`~6,676 MiB` (`6.52 GiB`)** shared read-only `RssFile` = **`~69.1 GiB`**, matching `mimalloc`'s reported OS `peak rss: 69.0 GiB`.

However, `mimalloc v3.4.5` reports only **`10.2 GiB` `peak commit`** (`12.0 GiB` reserved across `10` arenas, `159.6 K` pages of which `159.5 K` = `99.9%` are abandoned, `35` mmaps). Inspecting the live `lean` process mid-run (`/proc/<pid>/smaps` at `VmRSS = 57.6 GiB`, `RssAnon = 49.7 GiB`, `RssFile = 6.52 GiB`, `RssShmem = 0`, `56,506` total VMAs, `406` anonymous VMAs) explains where the other `~52 GiB` resides:

- **`>= 1 GiB` anonymous VMAs**: `27,408.1 MiB` (`26.8 GiB`)
  - `7,738.1 MiB` contiguous `rw-p [anon]`
  - **`6,691.3 MiB` `rw-p [heap]` (glibc `brk`!)**
  - `2,448.4 MiB` contiguous `rw-p [anon]`
  - Two `~2,048 MiB` + six `~1,024 MiB` `rw-p [anon]` arenas (`mimalloc`'s `~10.2 GiB` committed arenas)
- **`32 MiB .. 256 MiB` anonymous VMAs**: `23,692.4 MiB` (`23.1 GiB`, e.g. `188.9`, `156.3`, `148.2 MiB` mappings)
- **`< 32 MiB` anonymous VMAs**: `54.1 MiB`

### 3.3 Engineering Conclusions for `#16`

1. **Bottleneck is 98.7% C++ kernel reduction (`type checking`)** inside a single `decide +kernel` call — not `MetaM`, not tactic elaboration (`3.56 ms`), not typeclass inference (`0.98 ms`), and not imports (`294 MiB` anon).
2. **Only ~16% (`10.2 / 62.6 GiB`) of peak `RssAnon` sits in `mimalloc`'s tracked arena pool**; the remaining ~`52 GiB` is held in glibc `[heap]` (`6.69 GiB`) and direct anonymous `mmap` VMAs (`libleanshared.so` / C++ kernel `std::` containers / GMP / reduction caches). Consequently, `MIMALLOC_PURGE_DELAY=0` purges `5.1×` more (`16.9` vs `3.3 GiB`, `263 K` vs `18.2 K` purges), adds `+5.9%` wall time and `+1.55 GiB` `mem_peak`, and cuts `max_anon` by only **`2.5 MiB` (`0.004%`)**.
3. **Practical implication**: Single-lemma `decide +kernel` workloads of Case A's size cannot be squeezed into `48 GiB` pure RAM by compiler flags (`-DElab.async=false`, `MIMALLOC_PURGE_DELAY=0`). They require either proof-side reduction (splitting/witnessing/smaller kernel terms, `#14`/`#15`) or higher host RAM, while CI-side controls (`#22` admission + `#23` repeat-OOM cooldown) stop them from repeatedly thrashing the host or killing innocent siblings.

---

## 4. Live Job Metrics Window (`#11`)

Analyzed **1,732** job records exported from the production admin API (`2026-12-08T02:04:43Z` to `2026-12-17T16:40:36Z`, stratified sample: `1,000` rejected, `400` accepted, `200` cancelled, `132` error) using `python3 -m leanmem_pkg.metrics_report --anonymize-hosts` (full anonymized JSON saved in `benchmarks/live_window_2026_12_anonymized.json`, zero raw identifiers or hostnames):

- **Deduplication**: `1,732` unique records (`0` duplicates dropped), spanning `51` anonymized worker IDs (`standard: 1,027`, `grh: 663`, `statement: 42`).
- **Task concentration & repeat loss**: `683` unique `task_id`s; `1,332` failed attempts across `376` unique `task_id`s (**`376` first failures, `956` repeat failures = `71.8%`**).
- **Category breakdown** (strictly keeping raw `oom_killed` without cgroup evidence as `unverified_oom_flag`):
  - `ok`: `400`
  - `compile_error`: `924`
  - `cancelled`: `200`
  - `unknown` (needs verification, e.g. `worker_exception`, `worker_lease_expired`): `95`
  - `replay_failed`: `59`
  - `compile_timeout`: `29`
  - `unverified_oom_flag`: `16` (`14` `standard`, `2` `grh` — none with attached cgroup `oom_kill` events yet)
  - `replay_timeout`: `9` (`8` `standard`, `1` `grh`)
  - `kernel_oom`: `0`, `zram_thrash_abort`: `0`, `lean_mem_exception`: `0`
- **Telemetry `#8` coverage**: **`0 / 1,732`** records contain any `#8` field (`missing_phase_peak: 1,732`), directly motivating `goldbach-ci` PR #164.

---

## 5. Cross-Platform Peak Calibration & `Init`-Only Baselines (`#7`, `#9`, `#13`, `#15`)

- **`#9` `peak_calib check`** (touched 8 MiB and 32 MiB child allocator, 80 ms hold):
  - **Linux 7.0.0** (`wait4.ru_maxrss`, KiB): `21.78 MiB` (8 MiB), `45.80 MiB` (32 MiB), delta **`+24.02 MiB`** (expected `+24.0 MiB`).
  - **Windows** (`GetProcessMemoryInfo.PeakWorkingSetSize`, bytes): `23.14 MiB` (8 MiB), `47.31 MiB` (32 MiB), delta **`+24.17 MiB`** (expected `+24.0 MiB`).
- **`#7` `import_baseline`** (`Init`-only, Lean 4.36.0, Linux, `-j1 -DElab.async=false`):
  - `empty_init.lean`: `462.84 MiB` (`0.228 s`)
  - `defs_init.lean`: `472.38 MiB` (`0.258 s`, `+9.54 MiB` rough delta)
  - `proof_init.lean`: `472.46 MiB` (`0.268 s`, `+9.62 MiB` rough delta)
- **`#6` `bench run`** (`benchmarks/manifests/small.json --runs 5`, Lean 4.36.0, Linux, alternating order): all paired runs succeeded (`unpaired_failures: []`, `warnings: []`; e.g. `multi_decl_small` paired peak deltas `-0.04` / `-0.03 MiB`).
- **`#13` `sweep`** (Lean 4.36.0, Linux, two scales, `--runs 2`):
  - Scale 1 (`--start 7 --count 17 --chunks 1 4 8 17`): selected `monolithic` (`chunk=17`, `480.43 MiB`, `0.345 s`, 6 decls, `64,920 B` `.olean`).
  - Scale 2 (`--start 7 --count 33 --chunks 4 8 16 32`):
    - `chunk=4`: `480.23 MiB`, `0.497 s` (Pareto)
    - `chunk=8`: `482.29 MiB`, `0.468 s` (Pareto)
    - `chunk=16`: `486.44 MiB`, `0.463 s` (Pareto, selected)
    - `chunk=32`: `494.54 MiB`, `0.531 s` (dominated)
- **`#14` `selfcheck`** (Lean 4.36.0, Linux): `IntervalTemplate.lean` (`ok=true`, `475.88 MiB`, `0.291 s`, axioms `[propext]`), `ContinuationTemplate.lean` (`ok=true`, `480.29 MiB`, `0.311 s`, axioms `[]`), plus both negative fixtures (`WrongBoundary.lean`, `ForgedState.lean`) rejected.
- **`#15` `witness compare`** (`--start 7 --count 17`, Lean 4.36.0, Linux):
  - Kernel search: `480.30 MiB`, `0.362 s`
  - External witness (`153 B` JSON, `53 µs` Python search): `486.87 MiB`, `0.526 s` check (`#print axioms`: `[propext, Quot.sound]`, all 4 negative fixtures rejected).
