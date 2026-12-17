"""Generate and measure equivalent monolithic and chunked Lean checks."""

import argparse
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time


def generate(start, count, chunk):
    if start < 0 or count < 1 or chunk < 1:
        raise ValueError("expected start >= 0, count >= 1 and chunk >= 1")
    prelude = Path(__file__).with_name("Range.lean").read_text(encoding="utf-8")
    lines = [prelude, "namespace LeanMem", "set_option Elab.async false", ""]
    target = f"theorem result : check exampleAt {start} {count} = true := by"
    if chunk >= count:
        lines += [target, "  decide +kernel"]
    else:
        # Form a balanced tree so each join refers to two adjacent ranges.
        level = []
        for lo in range(start, start + count, chunk):
            n = min(chunk, start + count - lo)
            name = f"part_{lo}_{n}"
            lines += [f"private theorem {name} : check exampleAt {lo} {n} = true := by",
                      "  decide +kernel"]
            level.append((lo, n, name))
        while len(level) > 1:
            merged = []
            for i in range(0, len(level) - 1, 2):
                lo, a, left = level[i]
                _, b, right = level[i + 1]
                name = f"part_{lo}_{a + b}"
                lines += [f"private theorem {name} : check exampleAt {lo} {a+b} = true :=",
                          f"  join exampleAt {lo} {a} {b} {left} {right}"]
                merged.append((lo, a + b, name))
            if len(level) % 2:
                merged.append(level[-1])
            level = merged
        lines += [target, f"  exact {level[0][2]}"]
    return "\n".join(lines + ["#print axioms result", "end LeanMem", ""])


def windows_peak(proc):
    import ctypes as c
    from ctypes import wintypes

    class Counters(c.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD),
                    ("peak", c.c_size_t), ("rest", c.c_size_t * 7)]

    query = c.WinDLL("psapi", use_last_error=True).GetProcessMemoryInfo
    query.argtypes = [wintypes.HANDLE, c.POINTER(Counters), wintypes.DWORD]
    query.restype = wintypes.BOOL
    data = Counters()
    peak = 0
    while proc.poll() is None:
        if query(proc._handle, c.byref(data), c.sizeof(data)):
            peak = max(peak, data.peak)
        time.sleep(0.005)
    if not peak:
        raise RuntimeError("No working set measurements for Lean")
    return peak


def measure(lean, path):
    started = time.perf_counter()
    cmd = [lean, "-j1", "-o", path.with_suffix(".olean").name, path.name]
    log = path.with_suffix(".log")
    with log.open("wb") as output, subprocess.Popen(
        cmd, cwd=path.parent, stdout=output, stderr=subprocess.STDOUT
    ) as proc:
        if os.name == "nt":
            peak = windows_peak(proc)
        else:
            _, status, usage = os.wait4(proc.pid, 0)
            proc.returncode = os.waitstatus_to_exitcode(status)
            peak = usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024)
    seconds = time.perf_counter() - started
    text = log.read_text(encoding="utf-8", errors="replace")
    if proc.returncode or "sorryAx" in text or "Lean.trustCompiler" in text:
        raise RuntimeError(f"{path.name} failed, see {log}\n{text[-1200:]}")
    return {"peak_mib": round(peak / 2**20, 2), "seconds": round(seconds, 3)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--count", type=int, default=64)
    parser.add_argument("--chunk", type=int, default=8)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--out", type=Path, default=Path("out"))
    parser.add_argument("--generate-only", action="store_true")
    args = parser.parse_args()
    if args.start < 0 or not 0 < args.chunk < args.count or args.runs < 1:
        parser.error("require start >= 0, 0 < chunk < count and runs >= 1")
    if args.out.exists() and any(args.out.iterdir()):
        parser.error("choose an empty output directory")
    args.out.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name, chunk in [("Whole", args.count), ("Split", args.chunk)]:
        path = args.out / (name + ".lean")
        path.write_text(generate(args.start, args.count, chunk), encoding="utf-8")
        paths[name] = path
    if args.generate_only:
        return
    import shutil
    lean = shutil.which("lean")
    if not lean:
        parser.error("Lean not found on PATH. Generated input files are available.")
    version = subprocess.check_output([lean, "--version"], cwd=args.out, text=True).strip()
    rows = []
    for i in range(args.runs):
        for name in (["Whole", "Split"] if i % 2 == 0 else ["Split", "Whole"]):
            row = {"run": i + 1, "variant": name, **measure(lean, paths[name])}
            print(json.dumps(row), flush=True)
            rows.append(row)
    medians = {name: statistics.median(r["peak_mib"] for r in rows if r["variant"] == name)
               for name in paths}
    result = {"lean": version, "platform": sys.platform, "start": args.start,
              "count": args.count, "chunk": args.chunk, "samples": rows,
              "median_peak_mib": medians}
    (args.out / "report.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print("Median peak MiB", medians)


if __name__ == "__main__":
    main()
