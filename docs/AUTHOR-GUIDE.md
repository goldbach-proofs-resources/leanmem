# Author Guide: Splitting Heavy Lean 4 Declarations (#14)

Having multiple modules does not prevent a single declaration from exhausting
worker memory during elaboration or kernel checking. This guide helps proof
authors and proof-writing agents locate a heavy declaration locally, choose a
rewrite template, and verify the result without weakening verification policy.

> **CI policy:** CI compiles raw submissions exactly as uploaded and never
> rewrites user source automatically. Keep raw private submissions and full logs
> outside this repository.

## 1. Run the local self-check

Use Lean 4.36.0 (matching [`lean-toolchain`](../lean-toolchain)) with `-j1` and
an explicit wall timeout. Optionally add `-M <MiB>` for an early RSS check:

```sh
# For Init-only files (4096 MiB is too low for Mathlib imports):
python -m leanmem_pkg.selfcheck MyProof.lean --out out/selfcheck -M 4096 --timeout 180
# For Mathlib-importing files (use >= 12288 MiB; e.g. 32768 for standard, 49152 for grh):
python -m leanmem_pkg.selfcheck MyProof.lean --out out/selfcheck -M 32768 --timeout 180
```

Add `--profile` to run a declaration-prefix sweep and emit `heaviest_decl_hint`:

```sh
python -m leanmem_pkg.selfcheck MyProof.lean --out out/selfcheck --profile --timeout 180
```

### Important caveat: `-M` RSS check vs. cgroup hard limits

Lean's `-M` flag periodically checks **process RSS (`VmRSS`) only**, **including**
shared read-only Mathlib `.olean` mappings (~6.2–6.8 GiB `RssFile`), and raises
`SIGABRT` when exceeded. Setting `-M 4096` on a Mathlib-importing file aborts
immediately during `import Mathlib` (see [`CASE-STUDY-2026-12.md`](CASE-STUDY-2026-12.md#22-case-b-1-theorem-1-decide-kernel-8-gib-cap-swap0)).
Conversely, `-M` does **not** cover the full cgroup's RAM plus swap/ZRAM or page
cache, and it is **not** guaranteed to trigger before a kernel cgroup OOM kill or
a thrash-monitor abort. Always keep an OS cgroup hard limit and a wall-clock
timeout alongside `-M`.

## 2. Locate the heaviest declaration (`#10`)

Run the progressive declaration-prefix profiler against the same imports:

```sh
python -m leanmem_pkg.profile MyProof.lean --out out/profile --disable-async
```

Notes:
- `-j1` alone does **not** disable asynchronous elaboration; pass
  `--disable-async` (`-DElab.async=false`) as a separate single factor.
- Prefix peak delta equals full fresh-process recompilation of prefix `0..k`
  minus `0..(k-1)`, **not** the isolated allocation of declaration `k`.
- Peak memory is **not** assumed monotonic; negative deltas are preserved.
- Compare against an empty-import body (`python -m leanmem_pkg.import_baseline`)
  before blaming a single lemma when imports already dominate peak memory.

## 3. Choose a rewrite template

Inspect the heaviest declaration reported by `profile`:

| Pattern in `#10` profile | Recommended template | How it works |
| --- | --- | --- |
| Independent finite range / case splits checked by `decide +kernel` or repeated symmetric subgoals | [`templates/IntervalTemplate.lean`](../templates/IntervalTemplate.lean) | Proves disjoint `private theorem` chunks and merges adjacent intervals via a covering lemma (`intervalAll_merge`). |
| Sequential tactic/state evolution where step `k+1` depends on step `k` | [`templates/ContinuationTemplate.lean`](../templates/ContinuationTemplate.lean) | Passes an explicit intermediate `State` and invariant `Inv`, proves bounded segments `Steps s_i s_j`, and combines them with `Steps.trans` (zero new axioms). |
| Kernel search over candidates (`List.any`) inside a finite decidable check | [`Witness.lean`](../Witness.lean) + `python -m leanmem_pkg.witness` | Moves candidate search outside Lean and checks only the certificate in the kernel (`verifyInterval_sound`). |

### Negative counterexamples

Check that boundary mistakes or forged checkpoints are rejected by Lean's type
checker (not silently masked):

- [`templates/negative/WrongBoundary.lean`](../templates/negative/WrongBoundary.lean) — gap between `[0, 4)` and `[5, 8)` fails to merge.
- [`templates/negative/ForgedState.lean`](../templates/negative/ForgedState.lean) — mismatched intermediate `State` fails `Steps.trans`.

## 4. Audit target, source guards, and axioms (`#2`)

After rewriting, verify:
1. The exported theorem name, namespace, binder list, and type are **identical**
   to the original target.
2. No forbidden constructs (`sorry`, `sorryAx`, `native_decide`, `bv_decide`,
   `ofReduce`, `reduceNat`, `reduceBool`, `Lean.trustCompiler`, custom `axiom`,
   `unsafe`, `implemented_by`, `extern`) appear in source.
3. `#print axioms` matches `goldbach-ci` policy (`propext`, `Classical.choice`,
   and `Quot.sound` are permitted by default; use `--policy propext-only` or
   `--strict` to restrict).

```sh
python -m leanmem_pkg.audit --source MyProof.lean --log out/selfcheck/MyProof.log --policy goldbach-ci
```

## 5. Before / after comparison table (template)

Record authorized anonymized rewrite measurements under identical toolchain,
`-j1`, cache policy, and timeout. Do not extrapolate synthetic numbers to
production proofs.

| Case | Target identical | Audit status | Peak MiB (before -> after) | Seconds (before -> after) | Notes |
| --- | --- | --- | --- | --- | --- |
| `synthetic-sample` (`start=0, count=64, chunk=8`, from `benchmarks/sample_report.json`) | Yes | `ok` (`propext` added vs `[]`, permitted) | `320.0 -> 272.0` (median, 5 paired runs, 1 warmup) | `1.70 -> 1.62` | Fixed synthetic fixture; not a production proof. |
| `<authorized-anonymized-case>` | Pending | Pending | Pending | Pending | Populate in private authorized run without raw source/logs. |
