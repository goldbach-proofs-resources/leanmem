from pathlib import Path
from statistics import median
import json, os, re, subprocess, sys, tempfile
sys.path.insert(0,str(Path.cwd()))
from leanmem_pkg import witness, audit

start, count, chunk=map(int,sys.argv[1:])
pairs=witness.generate_witnesses(start,count)["pairs"]
cases=[witness.generate_witness_lean(start,count,pairs,chunk=chunk or None,compact=c) for c in (False,True)]
tc=Path("lean-toolchain").read_text().strip()
env=dict(os.environ,ELAN_TOOLCHAIN=tc)
def run(work,command):
    proc=subprocess.run(["/usr/bin/time","-f","%M %e","-o","usage.txt",*command],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,cwd=work,env=dict(env,LEAN_PATH=str(work)),timeout=130)
    if proc.returncode != 0:
        print(proc.stdout[-1400:])
        raise RuntimeError((command,proc.returncode))
    rss,elapsed=(work/"usage.txt").read_text().split()
    return int(rss),float(elapsed),proc.stdout
trials=[[],[]]
for i in range(6):
    for c in (i%2,1-i%2):
        with tempfile.TemporaryDirectory() as tmp:
            work=Path(tmp)
            (work/"Case.lean").write_text(cases[c])
            mem,elapsed,log=run(work,["lean","-j1","-o","Case.olean","Case.lean"])
            verified=audit.audit_source(cases[c],log_text=log,expected_start=start,expected_count=count,require_axiom_report=True)
            assert verified["ok"],verified["errors"]
            axioms=audit.parse_print_axioms(log)["LeanMem.result"]
            assert sorted(axioms)==["Quot.sound","propext"],axioms
            replay,rt,output=run(work,["leanchecker","-v","Case"])
            row=[mem,elapsed,replay,rt]
            print("PAIR",start,count,chunk,i,c,row)
            if i:
                trials[c].append(row)
for version,data in enumerate(trials):
    print("MEDIAN",start,count,chunk,version,[median(col) for col in zip(*data)])
