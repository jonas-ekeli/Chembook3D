---
name: chembook-energies-and-checks
description: "What Chembook3D is and how it computes: the programs it imports (Gaussian, ORCA, xTB, CREST, ioChem-BD), its key ideas (node, transition, reaction step, branch, group, level of theory), relative energies within one level, E/H/G/G_qh, quasi-harmonic G, the 1 atm or 1 M standard state, units, the warnings (W-IMAG-TS, W-NOFREQ and the rest), validation and limits. Use when the person asks what the app supports, why a value is n/a or flagged, or how an energy is computed."
---

<!-- Written by scripts/make_skills.py from the docs; do not edit. -->

The text below is Chembook3D's own documentation (README and user guide), copied by
`scripts/make_skills.py`. It is written to the person: "you" is the person, and "Claude" is you.
Answer from it, in a few sentences, with its exact button names, menu paths and commands; never
add a step it does not have. Give the link to the section you used. If it does not answer the
question, say so and point to the [user guide](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md).

Take values from the app with the notebook tools; this text explains them. Your own rules in CLAUDE.md come first where they say more. Where to change a unit, the temperature or the standard state is the `chembook-settings` skill.

## What it does

- **Keeps a mechanism study in one place.** Every structure is a card on a canvas, joined to the
  next by a transition. Reaction steps, branches (one per catalyst or pathway), groups of
  conformers and notes sit on the same canvas. The investigation is a normal folder you can copy,
  back up or sync through a private GitHub repository.
- **Reads your output files.** Gaussian, ORCA, xTB, CREST and ioChem-BD CML (Gaussian jobs).
  Geometries, energies, frequencies and thermochemistry come from the file, never typed in, and
  the file itself is copied into the investigation.
- **Computes energies by stated rules.** Relative energies only within one level of theory,
  quasi-harmonic free energies validated against a reference script, and a visible warning on
  every value that rests on something doubtful (a TS without exactly one imaginary frequency, an
  unconverged optimization, spin contamination, and more).
- **Analyses on top.** Energy profiles, the energetic span model (TOF, TDTS, TDI), selectivities
  (ΔΔG‡, ee/de), conformer populations and equilibration times, buried volume and steric maps.
- **Shows structures in 3D.** View, measure, overlay and animate (optimizations, scans, IRCs,
  normal modes). Coordinates are edited as text or in a small builder; editing a structure that
  already has calculations makes a new, derived node, so results stay with the geometry they
  belong to.
- **Runs quick calculations on this computer.** Optional local jobs refine a structure with
  GFN2-xTB, g-xTB, the machine-learned MACE-OMOL-0 or a fast DFT method (B97-3c, r2SCAN-3c,
  ONIOM) through Psi4: optimizations,
  transition-state searches, relaxed scans and frequencies, imported onto the node when done,
  a TS guess between two minima joined by an edge (MACE-OMOL-0), and DFT single points on a
  node's structure (PBE-D3M(BJ)/def2-TZVP by default).
- **Works next to your cluster.** An optional terminal on Saga or another SSH server lists, inspects
  and imports output files there without copying them by hand. With a small helper installed on
  Saga, Claude can also prepare and submit Gaussian jobs there through a fixed set of checked
  operations; these need two tools of your own on Saga
  ([Claude's jobs on Saga](https://github.com/jonas-ekeli/Chembook3D/blob/main/README.md#claudes-jobs-on-saga-optional)).
- **Archives finished calculations.** A script you run yourself copies an investigation's
  calculation files from the cluster to long-term storage, one folder per job, checks them by
  SHA-256, and updates the original paths; a separate script you copy over yourself removes the
  originals.
- **Records history.** Every change, by you, an import or Claude, is in an append-only history,
  and an import can be undone.

## Key ideas

| Term | Meaning |
|---|---|
| **Investigation** | One study, one folder: a SQLite database plus copies of the imported output files. |
| **Node** | One structure (a minimum or a transition state) with its geometry, charge and multiplicity. A free species (ethylene, a product) is a node that joins or leaves on a transition. |
| **Transition** | A directed edge between two nodes: one elementary step. The step is kept separate from the reaction step it realises. |
| **Reaction step** | A stage of the mechanism ("Ethylene complex 3"). Nodes are placed on stages; profiles follow stages in order. |
| **Branch** | A line of descent, for example one catalyst. Each node belongs to one branch, and lineage is recorded as you work, never rebuilt from which conformer happens to be lowest. |
| **Group** | Conformers or rotamers of one state. A representative stands for the group; populations are Boltzmann weights. |
| **Calculation** | One job step read from a file (optimization, frequency, single point, scan, IRC), with its results. |
| **Level of theory** | Program, method, basis, dispersion, solvation model and solvent. A single point is paired with the level its geometry was optimized at, as in *SP level // geometry level*. |

## How it is built

Chembook3D is a Python server and a browser interface that run on your own computer. Nothing is
hosted, there is no account, and the server only listens on `127.0.0.1`.

- **One database per investigation.** All records live in `investigation.sqlite` inside the
  investigation folder; imported outputs are copied into `files/` with their SHA-256 checksum.
  Paths are stored relative, so a folder moves between Windows and Linux. Opening an older
  investigation backs up the database before upgrading its schema.
- **All rules live in the server.** Identity, lineage and energy rules are Python services; the
  interface only shows what the server computes. Claude, through `chembook3d mcp`, uses the same
  HTTP API as the interface, asks before deleting anything, and its changes are marked "claude"
  in the history.
- **The optional parts stay optional.** Sync, the HPC terminal, the Claude panel, cloud jobs and
  local jobs are each switched on by you, and the notebook works without any of them. See the
  [user guide](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md).

Developers and coding agents: [docs/architecture.md](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/architecture.md) is the same picture
with the module paths, and [docs/code-map.md](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/code-map.md) says where each feature lives.

## From output file to energy

1. **Detect and parse.** The program is recognised from the file's content. The parsers are
   written for this app (not a general library), and every value the app uses is read from the
   file; if a value is missing, it is reported, not guessed.
2. **Match the geometry.** A calculation is attached to a node only if its final geometry matches
   the node's within 0.001 Å RMSD after alignment (same atoms in the same order). Within 0.05 Å it
   is flagged as a possible duplicate and you choose. Both tolerances are defaults you can change
   in Settings. A different geometry becomes a derived node.
3. **Preview, then commit.** You see the proposed nodes, levels and warnings before anything is
   written. The commit is one transaction, and the history entry it writes lets you undo the
   whole import later. A folder can be imported in one batch the same way.

## How energies are computed

**Only within one level of theory.** A relative energy is the difference of two values at the
same *composite level* (single-point level // geometry level) and the same energy type. If one
node lacks a value at that level, the difference is shown as n/a: the app never falls back to
another level or mixes levels to fill a gap. Calculations in another charge or multiplicity are
left out of a node's energies, and two spin states at one level give n/a rather than "the latest".

**Energy types.** E (electronic), H and G as printed by the program, and G_qh (quasi-harmonic).
A composite free energy combines the single point with the thermal correction from the frequency
job at the geometry level:

> G(SP // opt) = E(SP) + [G − E](frequency job at the opt level)

For MP2, double hybrids, CCSD(T) and similar, E is the method's own total energy, never the SCF
reference. Counterpoise and ONIOM jobs use their corrected or extrapolated totals.

**Quasi-harmonic free energy (G_qh).** Truhlar's method: real vibrational modes below a cutoff
(100 cm⁻¹ by default) are raised to the cutoff for the vibrational entropy only; the zero-point
and thermal energies use the frequencies as computed. Imaginary modes are left out and counted.
Temperature (298.15 K by default) and cutoff are set per investigation, and every change is in
the history. Linear molecules use the linear rotor, and a single atom (a halide ion, say) has
translational and electronic entropy only. The method follows
[`docs/reference/thermochem_corr_G16.py`](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/reference/thermochem_corr_G16.py), a script kept
verbatim as the reference.

**Standard state.** 1 atm (ideal gas) by default, and always labelled. Optionally 1 M, which adds
RT ln(24.4654) = 1.894 kcal/mol at 298.15 K to G and G_qh (never to E or H), at the temperature
each value was computed at. A free species can also be given its own concentration.

**Units.** Energies are stored in hartree as printed and converted with CODATA 2018 constants,
the same as the reference script (1 E_h = 627.5094740631 kcal/mol = 2625.4996394799 kJ/mol).
kcal/mol is the default display unit; kJ/mol, eV and hartree are offered.

**Analyses use the same values.** Profiles subtract a chosen reference node at one level and
balance atoms with the free species that join or leave. The energetic span model (Kozuch and
Shaik) gives the TOF, TDTS, TDI and degrees of TOF control; selectivity gives ΔΔG‡ from a
Boltzmann sum over each outcome's transition states (Curtin–Hammett) and from the lowest one;
conformer equilibria use Boltzmann weights and Eyring rates. Each analysis carries the warnings of
the values it used.

## Validation and checks

How the energy code is tested and what the app checks on each value. What it does not do is
under [Limits](https://github.com/jonas-ekeli/Chembook3D/blob/main/README.md#limits).

**Validated against a reference.** The quasi-harmonic free energy is tested against the
reference script on public Gaussian 16 outputs (a minimum and a transition state from the
[GoodVibes](https://github.com/patonlab/GoodVibes) examples). The app's correction agrees with
the script's own output to the digits it prints, and the test suite also runs the script itself
at other temperatures and cutoffs and compares. With the cutoff set below every mode, G_qh must
equal Gaussian's printed G correction within 0.01 kcal/mol, and linear molecules (HCN, CO₂)
must match Gaussian within 0.001 kcal/mol.

**Warnings are shown, not applied.** A warning never adjusts a value; where a value cannot be
used at all (for example a printed G at another pressure, or no frequency job for a composite
free energy) it is shown as n/a with its warning. Each value carries its checks to the canvas,
the profile (⚠), the energy table's Check column, its CSV export and every analysis:

| Check | Raised when |
|---|---|
| W-IMAG-TS · W-TS-NOFREQ | A transition state does not have exactly one imaginary frequency at its geometry level, or has no frequency job there. |
| W-IMAG-MIN | A minimum has an imaginary frequency. |
| W-FREQ-NONSTAT · W-OPT-INC · W-TERM | The frequency job is not at a stationary point, the optimization did not converge, or a job ended abnormally. |
| W-CONSTRAINED | A scan or frozen-coordinate optimization: not a free stationary point, so it never sets a geometry level. |
| W-SPIN | ⟨S²⟩ differs from S(S+1) by more than 10 % (or exceeds 0.1 for a singlet). |
| W-CHG | Calculations in another charge or multiplicity were left out. |
| W-NOFREQ · W-QH · W-PARSE | No frequency job at the geometry level, G_qh cannot be computed, or a value could not be read from the file. |
| W-TEMP · W-PRESSURE · W-STDSTATE | Values at different temperatures, a printed G at a pressure other than 1 atm, or gas-phase free species joining a solvated system at 1 atm. |
| W-SCALE · W-G-MODEL | Frequency scale factors, or the programs' free-energy models (RRHO, qRRHO, mRRHO), differ between nodes at one level. |
| W-GEOM · W-DUP · W-BALANCE · W-COMPARE | A calculation's geometry does not match its node, two nodes may be duplicates, atoms or charge do not balance across a transition, or a profile point has other atoms or another charge than the reference and gets no relative energy. |

A node's card warns about the optimization its geometry came from, not about an earlier or
replaced one (a constrained low-level pre-optimization, say): that one's warnings stay on its own
row, and reach the card only while energies at its level are shown.

**Nothing is entered by hand.** Energies come only from files, and are never used to choose
nodes or pathways for you. Rejected, failed and superseded nodes, and duplicate transition states,
are left out of selectivities.

**The file stays with the result.** Every calculation points to the copied output file and its
checksum, so any number can be traced back to the line it came from.

## Limits

- **Programs:** Gaussian, ORCA, xTB and CREST outputs, and ioChem-BD CML of Gaussian jobs. Other
  programs are added only when real public sample outputs exist to test against.
- **Free energy models:** G_qh is Truhlar's method only. ORCA's printed G (Grimme's qRRHO) is
  shown as printed, labelled with its model. No frequency scale factor is applied to G_qh; the
  frequencies are used as the program printed them.
- **Not a workflow engine:** apart from Claude's optional Gaussian jobs on Saga, the app does not
  submit or monitor jobs on clusters. It reads what they produce. Optional local jobs (GFN2-xTB, g-xTB, MACE-OMOL-0, fast DFT, a scan path by a fixed
  recipe, and a CREST conformer search on Linux, WSL included) and a cloud CREST conformer
  search are for quick structures, not production runs.
- **One user, one computer at a time.** No login, no server to share. Sync keeps several
  computers in step through git, one at a time.
- **Platforms:** tested on Windows and Linux (including WSL). macOS is untested.
