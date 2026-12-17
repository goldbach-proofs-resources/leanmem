# LeanMem

[线上内存治理路线图](ROADMAP.md) · [任务认领与进度](https://github.com/goldbach-proofs-resources/leanmem/issues/21) · [CI 工程任务](docs/CI-TASKS.md)

Start with [#19](https://github.com/goldbach-proofs-resources/leanmem/issues/19) to preserve expiring cases in authorized private storage.
The production work covers single-declaration failures, shared host budgets and Leck replay.
Keep raw submissions, access URLs and logs outside this repository.

| CI work in [goldbach-ci](https://github.com/Goldbach-Proofs/goldbach-ci) | Tracking issue |
| --- | --- |
| Share host memory across compilation and replay, retain backoff history | [#22](https://github.com/goldbach-proofs-resources/leanmem/issues/22) |
| Interrupt repeated single-process failures and evaluate early limits | [#23](https://github.com/goldbach-proofs-resources/leanmem/issues/23) |
| Test bounded freezing, targeted reclaim and recovery on isolated workers | [#24](https://github.com/goldbach-proofs-resources/leanmem/issues/24) |

LeanMem is an experimental tool for measuring peak memory during Lean 4 proof compilation.
It compares one `decide +kernel` check against a tree of independently checked
subranges with the same final statement. The Lean proof of `check_add` in
[`Range.lean`](Range.lean) justifies combining adjacent ranges.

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
