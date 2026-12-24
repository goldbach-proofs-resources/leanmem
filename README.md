# LeanMem

[线上内存治理路线图](ROADMAP.md) · [任务认领与进度](https://github.com/goldbach-proofs-resources/leanmem/issues/21) · [CI 工程任务](docs/CI-TASKS.md) · [灰度与回退手册](docs/PILOT-HANDBOOK.md) · [脱敏案例研究](docs/CASE-STUDY-2026-12.md)

Start with [#19](https://github.com/goldbach-proofs-resources/leanmem/issues/19) to preserve expiring cases in authorized private storage.
The production work covers single-declaration failures, shared host budgets and Leck replay.
Keep raw submissions, access URLs and logs outside this repository.

| CI work in [goldbach-ci](https://github.com/Goldbach-Proofs/goldbach-ci) | Tracking issue | PR(s) |
| --- | --- | --- |
| Cgroup v2 telemetry and failure taxonomy | [#8](https://github.com/goldbach-proofs-resources/leanmem/issues/8) | [#164](https://github.com/Goldbach-Proofs/goldbach-ci/pull/164) |
| Share host memory across compilation and replay, retain backoff history | [#22](https://github.com/goldbach-proofs-resources/leanmem/issues/22) | [#164](https://github.com/Goldbach-Proofs/goldbach-ci/pull/164), [#165](https://github.com/Goldbach-Proofs/goldbach-ci/pull/165) |
| Interrupt repeated single-process failures and evaluate early limits | [#23](https://github.com/goldbach-proofs-resources/leanmem/issues/23) | [#166](https://github.com/Goldbach-Proofs/goldbach-ci/pull/166) |
| Test bounded freezing, targeted reclaim and recovery on isolated workers | [#24](https://github.com/goldbach-proofs-resources/leanmem/issues/24) | [#167](https://github.com/Goldbach-Proofs/goldbach-ci/pull/167) |

LeanMem is an experimental tool for measuring peak memory during Lean 4 proof compilation.
It compares one `decide +kernel` check against a tree of independently checked
subranges with the same final statement. The Lean proof of `check_add` in
[`Range.lean`](Range.lean) justifies combining adjacent ranges.

## Compact witness verification

Pass `--compact` to `generate` or `compare` to use the optional
[bounded verifier](CompactWitness.lean). The default still uses
[the original verifier](Witness.lean).

```sh
python -m leanmem_pkg.witness generate --compact --start 0 --count 192 --chunk 16 --out-lean Case.lean
lean -j1 -o Case.olean Case.lean
LEAN_PATH=. leanchecker -v Case
```

Python supplies the same witness pairs and suggests an integer divisor bound
for each chunk. For each candidate `n`, Lean checks `n < (k+1)²` and tests
divisors from 2 through `min k (n-1)`. If a larger proper divisor existed, its
complement would be a divisor in the tested range. The soundness proof maps
successful checks to the original `primeTrial` and `verifyInterval_sound`.
The final theorem remains `check exampleAt start count = true` on the same
finite interval. No assumptions about Python's correctness are needed.

Standalone generation includes the extra proof, so small cases can use more
memory. For `--import-only`, compile `CompactWitness.lean` after `Witness.lean`
on the same `LEAN_PATH`. The generator rejects missing or excess pairs before
chunking. See the [boundary and rejection checks](tests/CompactWitnessChecks.lean).

## Optional synthetic benchmark

Use Python 3.9+ and Lean 4.36.0 on PATH. Run from the repository root.

```sh
python leanmem.py --count 64 --chunk 8 --runs 3
```

Each run compiles both files in fresh Lean processes with `-j1` and asynchronous
elaboration disabled. The order alternates between runs. Inspect the generated
Lean sources, axiom reports in the logs, and `out/report.json`. Use a new
empty directory with `--out` for each experiment. Add `--generate-only` to
inspect the inputs without running Lean.

The workload checks a finite Boolean predicate on even numbers starting at 4.
It is a synthetic benchmark. It makes no claim about the unbounded Goldbach
conjecture or memory savings on production proofs.

Peak memory is per process. Linux and macOS use the child process's maximum
RSS. Windows samples the peak working set and may miss a final spike.
Shared pages contribute to these metrics. They do not measure the combined
physical memory of concurrent workers.

## Local tests and CLI index

Run the Python stdlib test suite (no Lean installation required):

```sh
python -m unittest discover -s tests -v
```

With Lean 4.36.0 on `PATH`, the local equivalent of `.github/workflows/smoke.yml` is:

```sh
python leanmem.py --start 7 --count 17 --chunk 4 --runs 1 --timeout 180 --out out/smoke-local
lean -j1 -o Range.olean Range.lean
LEAN_PATH=. lean -j1 -o RangeSpec.olean RangeSpec.lean
LEAN_PATH=. lean -j1 -o Witness.olean Witness.lean
lean -j1 templates/IntervalTemplate.lean
lean -j1 templates/ContinuationTemplate.lean
```

| Command | Purpose | Issue |
| --- | --- | --- |
| `python leanmem.py --out out/exp [--timeout S] [--max-memory MiB]` | Generate and measure `Whole` vs `Split` with isolated per-run artifacts and evidence-based failure classification | `#1`, `#3`, `#4` |
| `python -m leanmem_pkg.audit --source F.lean [--log F.log]` | Source-guard, target/context, and `#print axioms` audit aligned with `goldbach-ci` (`propext`, `Classical.choice`, and `Quot.sound` allowed by default; use `--policy propext-only` to restrict) | `#2` |
| `python -m leanmem_pkg.bench summarize <report.json>` / `run <manifest>` | Paired peak/time deltas, dispersion, and manifest runner (`benchmarks/manifests/{small,medium,heavy}.json`) | `#6` |
| `python -m leanmem_pkg.import_baseline --empty ... --defs ... --proof ... --out ...` | Empty-import baseline and rough-estimate diffs (skips unavailable Mathlib) | `#7` |
| `python -m leanmem_pkg.peak_calib check` / `commands` | Cross-platform peak RSS / working-set calibration self-check | `#9` |
| `python -m leanmem_pkg.profile <file.lean> --out ...` | Declaration-boundary command splitter and progressive prefix profiler | `#10` |
| `python -m leanmem_pkg.metrics_report <files...>` | Deduplicated `goldbach-ci` job metrics summary across compile/replay phases | `#11` |
| `python -m leanmem_pkg.sweep --count N --chunks ... --out ...` | Chunk-size sweep, Pareto frontier, and budget-constrained selection | `#13` |
| `python -m leanmem_pkg.selfcheck <file.lean>` | Author local self-check (`-j1`, optional `-M`, timeout, exit reason); see [`docs/AUTHOR-GUIDE.md`](docs/AUTHOR-GUIDE.md) | `#14` |
| `python -m leanmem_pkg.witness generate\|compare ...` | Untrusted external witness generator paired with [`Witness.lean`](Witness.lean) | `#15` |
| `python -m leanmem_pkg.budget_sim [--scenario all] [--trace ...]` | Cross-tier shared parent-cgroup budget and fairness regression simulator | `#17` |
