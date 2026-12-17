---
name: install-local-methods
description: "Installing and using the calculation methods on this computer: the local tools (Psi4, tblite/GFN2-xTB, geomeTRIC), g-xTB, MACE-OMOL-0 and local DFT (B97-3c, r2SCAN-3c, PBE, ONIOM), where they install and how long it takes, Refine geometry, TS guess, single points and Local jobs. Use when the person asks how to install, set up or run a method locally."
---

<!-- Written by scripts/make_skills.py from the docs; do not edit. -->

The text below is Chembook3D's own documentation (README and user guide), copied by
`scripts/make_skills.py`. It is written to the person: "you" is the person, and "Claude" is you.
Answer from it, in a few sentences, with its exact button names, menu paths and commands; never
add a step it does not have. Give the link to the section you used. If it does not answer the
question, say so and point to the [user guide](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md).

You cannot install the tools: the person does, in Settings, Local calculations. `get_local_tools` tells you what is installed on this computer.

## Calculations on this computer

Chembook3D can refine a structure on your own computer: an optimization, a transition-state
search, a relaxed scan, or frequencies, imported onto the node when it is done. It is optional,
and meant for quick structures, not production runs. Windows and Linux on x86-64 are supported.

**Install the tools once.** Settings → **Local calculations** → **Install** downloads Psi4,
tblite, geomeTRIC and the dispersion corrections from conda-forge, about 1.5 GB, with no account.
It takes 5 to 10 minutes and keeps going if you close the tab. The tools go into the app's own
data folder (`%LOCALAPPDATA%\chembook3d\tools` on Windows, `~/.local/share/chembook3d/tools` on
Linux), never into an investigation. **Install g-xTB** adds the Grimme group's g-xTB (about
40 MB). **Install MACE-OMOL-0**, once you tick that you accept the model's licence (the Academic
Software License, non-commercial), adds a machine-learned potential trained on DFT data, in an
environment of its own (about 1.5 GB with the 422 MB model). The same section sets how many cores
and how much memory a job may use. Without the interface, `uv run python -m chembook3d.local_tools
install` (and `install-gxtb`, `install-mace --accept-licence`) does the same.

**Refine a structure.** **Refine geometry…** on a node (right-click menu or inspector) opens the
job dialog:

| Method | What it is |
|---|---|
| GFN2-xTB | Tight binding; seconds to minutes. |
| g-xTB | Newer tight binding, closer to DFT, a few times GFN2-xTB's cost (after **Install g-xTB**). |
| MACE-OMOL-0 | Machine-learned potential trained on DFT (after **Install MACE-OMOL-0**); seconds a step. Keeps pi-complexes and cycloaddition barriers that xTB loses; use its structures as guesses and take energies from DFT. |
| B97-3c, r2SCAN-3c | Fast composite DFT through Psi4; hours for a 70-atom metal complex. |
| ONIOM(r2SCAN-3c:GFN2-xTB) | r2SCAN-3c on the metal and the atoms around it, GFN2-xTB on the rest. |

Set the charge and multiplicity, then choose what to run: **Search for a transition state** (with
the reacting atoms, if you know them), a **Relaxed scan** of one coordinate, several coordinates
together, or a **2D grid** shown as a surface map (GFN2-xTB and g-xTB only), **Frequencies at the
result** (GFN2-xTB, g-xTB and MACE-OMOL-0), and held distances, angles or dihedrals. The dialog shows an
estimate of how long the job takes, which gets better after each job on this computer.

**Guess a transition state between two minima.** Select two nodes (or groups) joined by an
edge and choose **TS guess on this computer…** in the selection panel or its right-click menu
(after **Install MACE-OMOL-0**). The dialog matches the two structures' atoms, as a scan path does,
and lists the bonds that form and break. The job optimizes both ends with MACE-OMOL-0, joins them
with an interpolated path, searches for the saddle point from its highest point and checks that
the imaginary mode moves the reacting atoms; a few minutes for a 70-atom complex. The guess comes
back as a new TS node between the two, with notes saying how the bonds change and any warning
(two maxima along the path, a search that did not converge, a mode elsewhere). Optimize it as a
TS at your own level; its energy is not for comparison with DFT. **Correct the saddle with PBE
single points** (off by default) adds about half an hour for a 70-atom complex: the forming bond is
held at six lengths from the saddle toward the separated end, and the frame with the highest
PBE-D3M(BJ)/def2-SVP energy comes back as a second TS node below the first.

**Scan path on this computer.** The **Scan path…** dialog runs on this computer only, by a fixed
recipe, and no Claude session designs the path. Choose the **Method**: GFN2-xTB (the default),
g-xTB or MACE-OMOL-0 (one that is not installed is greyed, with the reason). The recipe stops at
the first path that passes its check or at its budget (at most four strategies or 60 minutes,
which the dialog shows as **Time at most**): for a TS end with an imaginary mode, downhill from
the TS first; then one concerted relaxed scan of the coordinates driven together, from the start's
values to the end's (the bonds that form or break, the bonds that turn by more than 30°, and any
coordinate held at a TS end), or only your own under **Drive these** when you give some (at most
four); then the same in stages (bonds first, then dihedrals), each stage starting from the values
reached; then the same from the end back to the start. **Staged first** in the dialog puts the
staged scans first. **Constrain these** are held fixed in every try. Give the number of
**Points** a stage (15 by default); each is one constrained optimization, started from the one
before, so the dialog's estimate is per point times the points.

A path passes when it reaches the end on the reacting atoms (within 0.5 Å), has no jump over 0.5 Å
between neighbours, forms or breaks no other bond, and keeps the held and constrained
coordinates. Among paths that pass, the one with the lowest top comes back; when none passes, the
closest comes back marked as missed, with the reasons in its notes. Both ends need the same
atoms, so an edge where a species joins or leaves is refused. The path comes back on the edge, as
a path node with a chip, with notes on every strategy tried and what was driven; its top locates
the TS, but its energies are not for comparison with DFT. Paths sent to a cloud session before
this change stay listed under Cloud jobs and their results still import, but they cannot be
started again.

**Conformer search (CREST).** **Conformer search (CREST)…** on a node with coordinates (right-click
menu or the inspector's **⋯** menu) runs CREST's default conformer search on its structure with
GFN2-xTB (with the ALPB solvent of the node's level when ALPB knows it, otherwise gas phase) or
g-xTB (gas phase), the node's charge and multiplicity, and an energy window (6 kcal/mol by
default). It runs **on this computer** on Linux, which includes Chembook run inside WSL, with CREST
from the local tools (update the tools if they were installed before CREST was added); native
Windows shows this place unavailable, with the reason. It can also run in a **Claude Code cloud
session** on every system (see [Calculations in the cloud](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md#calculations-in-the-cloud)). Nothing is
imported by itself: **Open ensemble** in Local jobs or Cloud jobs opens the ensemble in the CREST
import preview, where you choose the conformers to keep.

**Single points.** **Single point on this computer…** on a node (right-click menu or inspector), or
**Single points on this computer…** for several selected nodes and groups (**Single points of the
members…** for one group), computes the energy of each structure as it is with Psi4, one job per
node, one after another. The default level is PBE-D3M(BJ)/def2-TZVP (about 10 minutes for a
70-atom complex on 4 cores); PBE-D3M(BJ)/def2-SVP (about 4 minutes), r2SCAN-3c, B97-3c and the
hybrid PBE0-D3(BJ)/def2-TZVP (about 20 minutes) are offered too, each with its estimate. Each comes back as a single-point calculation on its node, at the composite level of
the node's optimization, for example `Psi4 PBE-D3M(BJ)/def2-TZVP // MACE MACE-OMOL-0`; with a
frequency job at that geometry level (**Frequencies at the result**) the free energies at that
level follow. Use them to rank conformers and check guesses before your own HPC runs. r2SCAN-3c
lost the barrier of a Ru [2+2] step in a test, so it is not the default.

**Follow and import.** Jobs run one at a time, as programs of their own, so they keep running when
the app is closed. **Local jobs** in the top bar lists them with **Inspect** (live, every 5 s),
**Cancel** and **Show node**. Each job is a folder under `local-jobs/` in the investigation, which
sync leaves out; the result is imported onto its node when the job ends.
