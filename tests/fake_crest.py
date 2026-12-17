"""A stand-in for `crest` (D318, T-LOC-63, T-UI-128): prints its command line and CREST's headings,
writes a three-conformer ensemble of the input structure (the energies in hartree on the
comment line) and its list. With FAKE_CREST_HANG it waits a minute after its first heading."""

import os
import sys
import time

args = sys.argv[1:]
print("Command line input:")
print(" $ crest " + " ".join(args), flush=True)
lines = open(args[0]).read().splitlines()
n = int(lines[0])
print(" Initial Geometry Optimization")
print(" Meta-Dynamics Iteration 1")
print("*MTD   1 completed successfully ...        0 min,  3.1 sec", flush=True)
if os.environ.get("FAKE_CREST_HANG"):
    time.sleep(60)
print("  Multilevel Ensemble Optimization")
out = []
for k, e in enumerate((-10.0, -9.99, -9.98)):
    out.append(str(n))
    out.append(f"{e:18.8f}")
    for line in lines[2 : 2 + n]:
        el, x, y, z = line.split()[:4]
        out.append(f"{el:2s} {float(x) + 0.01 * k:16.10f} {float(y):16.10f} {float(z):16.10f}")
open("crest_conformers.xyz", "w").write("\n".join(out) + "\n")
open("crest.energies", "w").write("  1   0.000\n  2   6.275\n  3   12.55\n")
open("crest_dynamics.trj", "w").write("large\n")
print("CREST terminated normally.")
