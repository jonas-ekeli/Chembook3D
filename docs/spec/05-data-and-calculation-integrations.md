# 05 · Data and calculation integrations

_Chembook3D specification pack · v1.1 · 2026-09-29. This document covers records, files, import and parsing, calculation history, results, units and provenance. Requirements are in [04](04-functional-requirements.md) (FR-IMP, FR-FILE, FR-CALC, FR-EN)._

## 1. Records (logical)

| Record | Key fields |
|---|---|
| Node | id, label, role, charge, multiplicity, status, tags, notes, branch_id, step_id, group_id, derived_from_id, canvas position, geometry (elements, coordinates Å) |
| Calculation | id, node_id, type, program, program version, level_of_theory_id, geometry_level_id (for single points), job step index, termination (normal / abnormal / unknown), notes, parse warnings |
| Results | per calculation: E_scf (hartree), ZPE, H_corr, G_corr, H, G, T (K), P (atm), frequencies (cm⁻¹, with normal-mode displacements, kept compressed in a table of their own, D247), imaginary count, final geometry, rotational constants, symmetry number (if printed), multiplicity, masses, and the job's printed values kept verbatim for reference |
| LevelOfTheory | id, program, method, basis (or custom basis name), dispersion, solvation model, solvent |
| CustomBasis | name, description, optional raw definition text |
| SourceFile | id, calculation_id, stored relative path, original file name, origin device, origin path, import time, checksum (SHA-256), size |
| Step, Branch, GroupNode, Transition | as in [02 §2](02-domain-model.md) |
| HistoryEntry | id, timestamp, record type, record id, action, field, old value, new value, source (manual / import) |

## 2. File handling

- **Copy, never link** (D16). Copies go to `files/<calculation-id>/<original-name>`. They are read-only by convention and never rewritten.
- **Origin metadata** is required in the preview but may be left blank. The device name defaults to the last used (FR-SET-01).
- **Checksum:** the same checksum imported twice triggers a notice ("this file was already imported as …"). The user may still proceed.
- **Size:** there is no limit on file size. Performance targets are not set (see [06](06-architecture-and-operations.md)).
- Getting files from the cluster to the local machine happens outside the app (A2).

## 3. Parsers

| Program | Phase | Files | Scope |
|---|---|---|---|
| Gaussian | 2 | output (.log/.out) | FR-IMP-01 to 03 |
| ORCA | 5 | main output (.out) | FR-IMP-06, same kinds of results where printed |
| xTB | 5 | main output; a relaxed scan's `xtbscan.log` and a scan path's `path.xyz` (D112) | FR-IMP-07, same kinds of results where printed |
| CREST | 5 | conformer ensemble (multi-structure xyz with energies in comment lines) | FR-IMP-10 |

The exact input file variants beyond these (e.g. .fchk, .gjf, ORCA .hess, CREST rotamer files) are **not confirmed** (Q11). Parsers should be written so that more file kinds can be added.

**Parser library (P16):** use cclib for Gaussian and ORCA as a base where it covers the fields, plus small custom parsers for multi-step handling, route and keyword extraction, solvation and dispersion, and CREST and xTB. cclib is BSD-3 licensed. Tradeoff: faster and well tested, but it does not expose everything (e.g. solvation keywords, per-step metadata), so custom code is still required. Decide in phase 2. **Decided:** Gaussian (D61), ORCA and xTB (D64) use Chembook3D's own parsers; cclib is not used.

### 3.1 Gaussian specifics
- **Level of theory** comes from the route section: the method and basis token (e.g. `B3LYP/def2TZVP`), `EmpiricalDispersion=`, `SCRF=(model,solvent=…)`. `gen`/`genecp` bases are mapped to a custom basis name in the preview (FR-CALC-03).
- **Multi-step:** each `--Link1--` step and each compound job step becomes its own calculation on the same node when the geometry is unchanged, e.g. opt then freq at the same level. If a later step changes the geometry (another opt), the geometry of the last step at the highest level is used (D25), and earlier geometries are listed in the preview only. Steps that only prepare a later optimization of the file (an SCF guess, a single point or stability check, a frequency job at its start geometry) stay in the preview also when the file is imported onto a node that holds that geometry, unless the node takes its geometry from that step (D307).
- **Frequency job added later (D52, FR-IMP-13):** each step in the file is compared with the node's geometry; matching steps attach, the first geometry-changing step starts a derived-node offer.
- **"Highest level of theory"** is not something the app can rank reliably. Default: the **last** step. The preview shows the choice and lets the user override it (FR-IMP-02).
- **Termination:** "Normal termination" per step. A missing one means abnormal.
- **Correlated methods (D153):** a step's energy is the method's own printed total, never the SCF energy of its reference: `E(<name>)` after `E2(<name>)` for a double hybrid (B2PLYP, DSD-PBEP86, mPW2PLYP, PBE0-DH…), `EUMP2`, `EUMP3`, `UMP4(DQ|SDQ|SDTQ)`, `CCSD(T)=` and `QCISD(T)=`; in an optimization, each structure's. A correlated method whose total is not read (CCSD, QCISD, CISD, BD…, or a job cut off before it) gets no energy and W-PARSE "correlated energy (method)". ORCA's `FINAL SINGLE POINT ENERGY` already includes the correlation energy.
- **Counterpoise and ONIOM (D161):** a `Counterpoise=N` step's energy is the printed counterpoise-corrected total (`Counterpoise corrected energy =`, earlier `Counterpoise: corrected energy =`), each structure's in an optimization, with the BSSE (`BSSE energy =`) kept in the result's `printed`; the fragments' structures and energies (after `Counterpoise: doing …`) are skipped. An ONIOM step's method is its route word (`ONIOM(B3LYP/6-31G(D):UFF)`, no separate basis set) and its energy `ONIOM: extrapolated energy =`. A step whose last structure has no such total gets no energy and W-PARSE naming it.
- **Spin contamination (D162):** ⟨S²⟩ after each unrestricted SCF, before and after annihilation (`S**2 before annihilation x, after y`, else the `<S**2>=` line), the last of the step; ORCA's `Expectation value of <S**2>` and `Ideal value S*(S+1)` likewise. Kept as printed in the result's `printed`; W-SPIN beyond 10 % of S(S+1) (a singlet: above 0.1).
- **Thermochemistry model and frequency scale (D163):** a frequency step keeps `g_model` (Gaussian: RRHO) and `frequency_scale` in the result's `printed`: the factor a line "… frequencies scaled by x" names, else the route's `Scale=x` or `Freq=(Scale=x)` (an `opt freq`'s frequency step takes the first step's), else 1. Gaussian's printed frequencies stay unscaled; only its printed thermochemistry uses the factor. ORCA: `Scaling factor for frequencies = x (already applied!)` (the printed frequencies carry it), else `%freq ScalFreq x` in the input echo; `Quasi RRHO ... True` or "Vibrational entropy computed according to the QRRHO of S. Grimme" is qRRHO, `Quasi RRHO ... False` is RRHO. xTB: mRRHO, with the `scaling factor` of its thermo setup.

## 4. Thermochemistry

- Printed values (ZPE, H_corr, G_corr, T, P) are stored as parsed.
- **Composite G** (EN-4): `G = E_SP + (G − E)_freq`, where the frequency calculation is on the same node at the node's geometry level.
- **G_qh (Truhlar)** (EN-5, D49, D56). The reference implementation is Jonas's script `thermochem_corr_G16` (derived from GoodVibes). The app must reproduce it:
  - **Inputs** from the chosen frequency step only: real frequencies (imaginary ones excluded and reported), SCF energy of that step, molecular mass, multiplicity, rotational temperatures, rotational symmetry number.
  - **ZPE** = Σ ½hcν over the **unmodified** real frequencies.
  - **U_vib(T)** from the **unmodified** frequencies (harmonic, including ZPE); U_rot = 3/2 RT (non-linear; RT for a linear molecule, D164); U_trans = 3/2 RT; PV = RT.
  - **S_vib**: RRHO entropy per mode, with every frequency below the cutoff **replaced by the cutoff** (Truhlar). S_trans: ideal gas at 101 325 Pa. S_rot from rotational temperatures and the symmetry number. S_elec = R ln(multiplicity).
  - H = E_SCF + U_rot + U_vib + U_trans + PV; G = H − T·S; **G_corr,qh = G − E_SCF**.
  - Constants and conversions as in the script (CODATA 2018 SI values, 1 hartree = 627.5094740631 kcal/mol), consistent with P17.
  - **Linear molecules:** the script does not support them (D58); the app adds the linear rigid rotor (D164): one rotational temperature, U_rot = RT, S_rot = R(ln(T/(σΘ_rot)) + 1), the 3N − 5 vibrations the file lists, everything else as above. With cutoff 0 it gives Gaussian's printed G − E within 0.001 kcal/mol. Non-linear molecules are unchanged.
- **Parameters** (D58): T (default 298.15 K) and cutoff (default 100 cm⁻¹) are settings, and each stored G_qh value records the T and cutoff it was computed with. The energy-type drop-down labels it, e.g. "G_qh (298.15 K, 100 cm⁻¹)".
- **Multi-step files:** only the frequencies of the selected frequency step are used. (The reference script collects frequency lines from every step in a file, which double-counts modes if a file has two frequency jobs. The app deliberately differs here.)
- **Verification:** G_corr,qh must match the reference script's "Thermic correction" on the same single-frequency-job file within the test tolerance (P29). With no frequencies below the cutoff and T equal to the job's T, it must also match the job-printed G correction within tolerance.
- **Standard state** (D57, D95): by default no concentration correction; the gas-phase 1 atm reference is used, as in the script. As an option in Settings, G and G_qh are at 1 M: each molecule adds RT ln(V_m / 1 L mol⁻¹) with V_m = RT / 1 atm at the G_qh temperature (1.894 kcal/mol at 298.15 K). The reference script's values are those at 1 atm.

## 5. Units

| Quantity | Stored | Displayed |
|---|---|---|
| Energy | hartree | kcal/mol default; kJ/mol, eV, hartree selectable (D28, P14) |
| Coordinates | Å | Å |
| Frequencies | cm⁻¹ | cm⁻¹ |
| T, P | K, atm | K, atm |

Conversion constants are defined once, in one module, from CODATA 2018 (P17).

## 6. Provenance and consistency

| Concern | Rule |
|---|---|
| Where a value came from | Every result links to its calculation, which links to its copied source file and origin metadata. |
| Parsed and edited values | Parsed values are kept. User edits to level fields are stored as overrides, and both are viewable (FR-CALC-05). |
| Map versus data | The canvas and tables only render derived values. Nothing numeric is typed on the canvas (EN-1, FR-EN-08). |
| Geometry versus results | Results can never end up on a geometry they were not computed on (ID-5, ID-7, INV-6). |
| History | All changes are appended to the history (FR-HIST-01). |
| What validation means | Warnings report file contents (termination, imaginary counts). They do not establish that a structure or pathway is chemically correct (X6). |

## 7. Import and export formats

| Direction | Format | Status |
|---|---|---|
| Import | Gaussian, ORCA and xTB outputs, CREST ensemble | Confirmed (D8) |
| Import | xyz pasted as text | Confirmed (D20) |
| Import | SDF | Not discussed; out of scope for v1 unless requested |
| Export | xyz per node | Confirmed (D39) |
| Export | Energy table CSV | Confirmed (D44) |
| Export | Canvas and profile images | Confirmed; PNG and SVG (P18) |
| Export | Whole investigation | The folder itself; optional "Export as zip" (P8) |

## 8. Open items affecting this document

- Q100: failure markers in the wrapper log and supported edits to generated inputs (§9).
- Q11: file variants per program beyond the main output.
- Q32: duplicate tolerance default.
- Q34: whether calculations and energies can be entered manually without a file (not discussed; v1 assumes no, per EN-1).

## 9. Gaussian HPC wrapper workflow (D266)

### From a node request to a reaction-wide task (scoping)

Jonas wants to give the agent a scientific task in an investigation, ranging from work on one node to completing a set of calculations for a reaction. Choosing a default geometry from the viewer is still open. The investigation already exposes nodes, stored geometries, their levels of theory and calculation steps. A request can explicitly identify a displayed frame when that is the intended starting point.

Jonas's representative request is “Find a verified transition state for node X using this project's method.” The requested result includes a converged DFT TS optimization with one confirmed imaginary mode and a completed project single point on that optimized geometry. The node should retain the calculations and starting-geometry provenance so another request can reuse a valid TS or run just a missing single point.

| Stage | Agent action and evidence |
|---|---|
| Find a guess | Inspect X, its charge and multiplicity, project method, existing calculations and the adjacent intermediates. Reuse an appropriate guess or use the notebook's existing local ML or semiempirical guess tools. For example, `start_local_ts_guess` can use compatible endpoint structures. Record the source and atom mapping for the chosen guess. |
| Improve the guess | For a rough guess, pre-optimize with the relevant distances, angles or torsions held. Inspect the modes at that geometry. A mode moving the atoms along the intended coordinate is evidence to try an unconstrained project DFT TS optimization. A constrained structure remains a guess. |
| Recover a difficult TS | If the pre-optimization lacks a useful mode, or the TS search fails, use the preceding results to choose a revised constraint target or a scan along the relevant coordinate(s). Select a promising scan geometry for the next attempt and record why. Retry and resource limits remain open. |
| Verify and complete X | Check convergence and normal termination, then inspect the frequency result on the same unconstrained geometry at the project's TS level. Proposed interpretation of “verified”: exactly one imaginary mode whose atomic displacements support the intended elementary step. Record the frequency and evidence for that interpretation. `get_vibrational_modes` and `compare_structures` already provide relevant evidence for imported calculations. An ambiguous mode needs further evidence before the agent claims success. Run the project single point on the verified geometry in the correct electronic state and associate the successful result with X. |

For a set of alternating intermediates and transition states, the agent should inventory missing work and run independent jobs in parallel within the user's allocation. A difficult TS can depend on usable geometries from one or both adjacent intermediates. As soon as the needed geometries are ready it can proceed, while unrelated nodes continue. A TS single point depends on verification of its own TS. The set-level report should distinguish completed, pending and blocked nodes and give the outstanding calculation or scientific question for each.

#### Evidence from the three-stage Gaussian example (Q100)

The example uses three separate submissions. In the five-step preparation, the fourth step enables `ModRedundant` and freezes one interatomic distance at its starting value. The fifth step computes frequencies. The subsequent project TS job reads its geometry, basis and wavefunction guess from a checkpoint, releases the distance, optimizes and computes frequencies. The project single point reads the optimized geometry and guess from a checkpoint and supplies its own larger basis. In both handoffs the atom sequence and printed Cartesian coordinates agree after alignment. The wrapper logs identify the formatted checkpoint staged under each receiving job's name. They do not identify which earlier artifact supplied those bytes.

The constrained and unconstrained structures each have one imaginary vibrational frequency. The relative displacement of the selected atoms lies mainly along their separation in both modes. The constrained result supports the choice of starting geometry. For this node, Jonas accepted the converged, unconstrained TS because its sole imaginary mode opens and closes the selected bond. This evidence is sufficient to proceed to the project single point. For other nodes, use the intended elementary step to identify the motion to check. Where several bond changes matter, inspect their relative directions together, allowing for reversal of the whole mode.

If the expected motion is unclear from the node and its neighbors, the agent can consult project PDFs, search the literature, or look up a primary source online. When a source informs the assignment, record the citation and which motion it suggests, alongside the displacements observed in this calculation. If those displacements still leave the assignment ambiguous, keep the TS unverified.

In the local pilot, pass `freeze_distance` to `prepare_gaussian_job` as two distinct 1-based atom indices from the selected XYZ. The helper verifies the generated five-step minimum, adds `ModRedundant` to the optimization and inserts a single distance freeze at its starting value. The review shows the atom pair, complete revised input and its SHA-256 digest.

After the parent job finishes, `inspect_preoptimization_modes` takes its attempt ID. The helper checks the parent receipt, log and copied-back Gaussian output. For each imaginary frequency it reports the mode index, frequency and how strongly the two selected atoms move relative to one another along the bond. Reversing all displacements gives the same chemical interpretation. A mode is eligible only when its alignment with the bond is at least 0.5 and its bond share, the bond projection as a fraction of the mode's largest atom displacement, is at least 0.25 (D269). The agent uses this evidence and the intended elementary step to choose a guess. A component along the bond alone does not establish a TS.

`prepare_ts_from_preoptimization` takes the parent attempt, the inspected output's SHA-256 digest, selected mode index, cores and hours. A change to that output requires a new inspection. The local helper uses its fixed project TS job description to generate the unconstrained optimization and linked frequency calculation. Both steps read the receiving checkpoint. The mode index records the scientific reason for selecting the guess. The app binds the child to the investigation and presents the parent attempt, job ID, mode and checkpoint digest with the generated input. On approval the helper checks the source checkpoint again and stages those bytes in the fresh child submission directory under the receiving job's basename. The helper compares the formatted checkpoint's atom order, charge, multiplicity and Cartesian geometry with the parent input and frequency result. The local handoff accepts a copied-back `.fchk.gz` up to 64 MiB compressed and 256 MiB expanded.

Use synthetic fixtures in CI for the three-stage sequence. In the successful case the unconstrained optimization converges and its sole imaginary mode opens and closes the specified bond, which permits the single point. Change only the displacement vectors so the same imaginary frequency belongs to unrelated motion and verify that the single point stays pending. Check that the freeze applies only to the preparation, a constrained result cannot authorize a TS single point, and each child uses its selected parent's checkpoint. Cover a missing or changed checkpoint and a single point that starts from the pre-optimized geometry instead of the verified TS. Scans, ambiguous-mode follow-up, intermediate completion criteria, and authorization for concurrent work and retries remain open.

### Running the first workflow locally

From a checkout with development dependencies installed, run:

```text
uv run pytest -q tests/test_hpc_jobs.py tests/test_remote.py::test_local_preparation_submission_and_follow_up_through_mcp
uv run pytest -q tests/test_remote.py::test_preoptimization_checkpoint_to_ts_through_mcp
```

This exercises the app through MCP, the keeper and a loopback SSH subsystem. It uses synthetic water coordinates and a project job file. The generator and scheduler are local stand-ins. To try the workflow interactively, start the stand-in from the repository root:

```text
uv run python -m tests.fake_ssh_server --port 8767 --root .venv/hpc-demo/cluster --job-pilot-config .venv/hpc-demo/config
```

In a second PowerShell window at the repository root, start the built app with isolated settings:

```powershell
$env:CHEMBOOK3D_CONFIG_DIR = (Resolve-Path .venv/hpc-demo/config).Path
uv run chembook3d --port 8875
```

Open a local test investigation. In that app's server settings edit its Saga entry to host `127.0.0.1`, port `8767` and user `jonas`. Connect with the fixture password `correct horse` and code `123456`. Ask the agent to prepare `water.xyz` using `minimum.jd` on one node with 40 cores and 24 hours. The input, resources and attempt ID are available before submission. Request submission, expand **Review Gaussian input** in the app, then choose **Submit job** or **Refuse**.

To try a constrained pre-optimization in the same fixture, ask the agent to prepare `water.xyz` with `linked-minimum.jd` and freeze the distance between atoms 1 and 2. In the preview, step 4 should contain `Opt=(Tight,ModRedundant)` and `B 1 2 F`. Step 5 should still request frequencies. For the freeze, the helper supports bare `Opt` and the reviewed project options `Tight`, `RecalcFC=n` and `MaxCycles=n`. If it encounters another option, it identifies it before review.

For an interactive handoff test, approve that frozen water preparation on the loopback server. Its stand-in writes synthetic output and a compressed checkpoint. Ask the agent, “Inspect the imaginary modes of the pre-optimization I just submitted. If one opens and closes the distance between atoms 1 and 2, prepare the unconstrained project TS using that parent checkpoint, one node, two cores and one hour. Show me the parent job ID, selected mode and checkpoint digest before asking me to submit.” The fixture supplies one imaginary mode at −425 cm⁻¹. After review, the child stand-in supplies its own receipt and start log. The fixture demonstrates job handoff and makes no prediction about the potential energy surface of water.

The fixed read directory is `/cluster/work/gaussian-pilot`. The existing agent file-write toggle permits new files under its `geometries` subdirectory. The helper chooses a fresh attempt folder, verifies atom order and coordinates, and stages the approved revision in its own submission directory. The project job files and authorization records live outside the fake server's SFTP tree. Moving the user's terminal does not change either agent boundary.

Use `get_prepared_job` with the attempt ID after a lost reply. A recorded numeric receipt supplies `check_server_job` with its directory and job ID. A missing receipt after the wrapper has run leaves the attempt uncertain and blocks replay. The live Saga trial verified the enrolled minimum. The site helper also supports the archived TS acceptance procedure below. Agent-driven preparation of a new constrained parent on Saga, verification of the final TS, the single-point handoff, SDF, scans and IRC are later milestones.

### First Saga TS acceptance test using an archived pre-optimization

An operator can enroll one reviewed TS input and its starting checkpoint for the current Saga pilot enrollment. This lets the operator test the real wrapper and checkpoint staging without charging the project for another pre-optimization. The workstation checks the parent log, Gaussian calculations, selected imaginary mode, formatted checkpoint and project TS input. For operator-selected archives the downloaded files' local modification times describe the transfer. The operator supplies the original parent Slurm ID, which must match the log. The helper pins the reviewed manifest, input, checkpoint, existing pilot and wrapper. Only the operator can change the enrollment. The route, geometry and mode checks of the TS input run on the workstation when the bundle is made. On Saga the helper re-checks the digests, the two linked steps, the `%nproc`/`%mem` allowlist and the receiving checkpoint name, but not the route or other input content. The operator's enrollment is therefore the trust boundary for the TS input's content.

1. On the workstation with this checkout and the archive, run `uv run chembook3d saga-ts-bundle PARENT.inp CHILD.inp enrollment --parent-job-id ID --mode-index N` with the actual paths, original job ID and one-based Gaussian mode index. Keep the parent's matching `.log`, `.out` and `.fchk.gz` beside its input. Choose a new output directory. Inspect the command's report. Keep the bundle private with the project's calculation files.
2. Transfer the resulting `enrollment` directory and the matching `src/chembook3d/remote/saga_prepare.py` into `~/chembook-saga-ts/` on Saga using your usual authenticated transfer. In your Saga terminal run the following commands with the existing enrolled pilot:

   ```bash
   install -m 600 -- ~/chembook-saga-ts/saga_prepare.py ~/.local/lib/chembook3d/saga_prepare.py
   python3 ~/.local/lib/chembook3d/saga_prepare.py enroll-ts ~/chembook-saga-ts/enrollment
   ```

   Keep the TS attempt ID it prints. Re-enrolling the same bundle preserves the attempt. A different bundle for the same pilot enrollment is refused unless the operator adds `--replace` (D270, below).
3. Start the matching workstation checkout. If the old keeper is still running, log out of the open Chembook HPC sessions, close the app, wait a minute, reopen it and log into Saga with 2FA. Open the test investigation. Ask the agent, “Call `prepare_saga_ts` on Saga and report the attempt ID, parent Slurm ID, imaginary frequency, atom pair, input and checkpoint digests, and destination. Stop after preparation.” Compare the result with the operator's report. This step uses zero scheduler jobs.
4. To exercise review, ask the agent to call `submit_prepared_job` once for that attempt. Choose **Refuse**. `get_prepared_job` should still return `prepared` with no job ID. For a live calculation, request review again and choose **Submit job** only if you intend to run this molecule with the displayed allocation. The pilot uses one node, 40 cores and 24 hours. After approval use `get_prepared_job` and pass its `follow_up` arguments to `check_server_job`. A lost reply is recovered through the same attempt.

On 2026-11-28 the operator confirmed step 3 on Saga. The agent returned the enrolled attempt ID. The parent Slurm ID, selected mode and frequency, frozen atom pair, and SHA-256 digests of the TS input and starting checkpoint matched the workstation record. The operator then chose **Refuse** in the submission review. Before and after review, `get_prepared_job` reported `prepared` with a null job ID.

The operator subsequently approved the same attempt. The agent reported one submission request. It retrieved the Slurm job ID from the submitted attempt and used its follow-up arguments to find the matching wrapper start line. At that check, the wrapper had recorded no termination and the Gaussian output in scratch was outside the approved results directory.

On 2026-11-28 the operator asked the agent in the logged-in session to follow the same attempt to completion and verify it without resubmitting. `get_prepared_job` returned the recorded Slurm ID, and `check_server_job` with its follow-up arguments reported a normal wrapper exit. It also attributed the copied-back Gaussian output in the attempt's submission directory to that job. The unconstrained TS optimization converged on all four criteria with no frozen coordinate. The optimization and frequency steps both terminated normally. The frequency step reported exactly one imaginary frequency, −119.5591 cm⁻¹. From that step's own input-orientation coordinates and mode 1 displacements, the signed projection of the 1–2 relative displacement on the 1→2 bond is −0.734 (±0.02 from the printed rounding), with alignment 0.97. In the printed phase the two atoms approach, so the mode opens and closes the intended bond. The mode passes the D269 floor. The agent reported the TS as verified and submitted nothing further. This completes the first live TS acceptance test. Which minima the TS connects was not checked, which would need an IRC or mode-follow. The single point and attachment of both calculations to the node are later milestones.

#### Small molecule for repeated live TS tests

Use neutral singlet HCN ⇌ HNC isomerization for the next short calculation. This three-atom system exercises hydrogen transfer and fits the pilot's single-distance constraint. Start with the following geometry in ångströms, derived from the three saddle-point distances reported by [Lee and Rendell](https://www.sciencedirect.com/science/article/abs/pii/000926149190073I).

```xyz
3
HCN-HNC TS guess, neutral singlet
C  0.000000  0.000000  0.000000
N  1.194000  0.000000  0.000000
H  0.380092  1.125555  0.000000
```

Generate the parent with the project minimum job description and `nosub`. Check the atom ordering, then freeze N–H (atoms 2 and 3 in the XYZ) in the fourth step and retain the fifth-step frequency calculation. The operator prepares this parent on Saga. After it finishes, inspect the imaginary mode and its motion along N–H before using the checkpoint for the unconstrained project TS. For the child, require convergence and one imaginary mode in which C–H shortens as N–H lengthens, or vice versa.

On Saga, the operator generated the three-atom input with the project minimum job description and `nosub`. The input preserved the C, N, H order, neutral singlet and expected optimization options. For the manually submitted parent, `check_server_job` attributed the copied output to its Slurm receipt. The wrapper and all five Gaussian steps terminated normally. The constrained optimization converged in step 4. Step 5 reported three frequencies, one imaginary at −1065.4677 cm⁻¹. In the printed phase of mode 1, the bond projections computed from the step 5 input orientation and displacements were +0.265 for C–H and −0.762 for N–H. This supports selecting the constrained parent for the H-transfer TS optimization. The submission directory contained the 39,415-byte formatted checkpoint archive.

The project TS job description generated five steps from the HCN XYZ. For this checkpoint restart, retain steps 4 and 5 in a separate input with the same basename. Keep the Link1 separator between those two steps. Both read the checkpoint geometry, guess and basis. The workstation bundle command accepted the extracted child and all four parent files. It validated the formatted checkpoint against the parent frequency geometry and identified mode 1 on N–H with a projection of −0.762. The HCN child is ready for enrollment.

#### Replacing the enrolled TS bundle (D270)

The operator can replace the enrolled bundle, for example the Ru attempt with the HCN child, while earlier attempts stay readable by ID (D270, A196). The replacement needs a helper that includes D270, so the helper's SHA-256 changes. Update the workstation checkout first. Transfer its `src/chembook3d/remote/saga_prepare.py` and the new bundle as in step 2 above. In the Saga terminal, reinstall the helper with the same `install -m 600` command, then run:

```bash
python3 ~/.local/lib/chembook3d/saga_prepare.py enroll-ts ~/chembook-saga-ts/enrollment --replace
```

The helper writes the outgoing enrollment, without its signing key, to `ts-<old attempt>.retired.json` in `~/.local/lib/chembook3d`. It then enrolls the new bundle with a new signing key under a new attempt ID, which it prints. It leaves the earlier attempt's bundle copy, preparation receipt, claim and Slurm receipt unchanged. Repeating the command with the same bundle prints the same new attempt. Without `--replace`, a different bundle is still refused. Only this operator command can replace a bundle. Agent requests can neither enroll nor replace one.

The running keeper pins the earlier helper, so it reports a helper SHA-256 mismatch. At a convenient time, log out of the open Chembook HPC sessions, close the app, wait at least a minute for the keeper to exit, then start the updated checkout and log into Saga with 2FA. The keeper protocol is unchanged. Continue from step 3 with the new attempt.

For an earlier attempt, `get_prepared_job` still answers by its ID. A submitted attempt returns its recorded Slurm ID and `follow_up` for `check_server_job`. An attempt that never reached the wrapper reports `rejected` and no job ID, with the detail "Retired by the operator before submission." A claim without a receipt stays `uncertain`. The keeper and the helper refuse preparation and submission of a retired attempt. `prepare_saga_ts` offers only the current bundle.

### One node on Saga without hand enrollment (D271)

_Proposed 2026-11-28 and confirmed by Jonas the same day (D271, answering Q103–Q108). The parent (FR-SSH-24), the TS child (FR-SSH-25) and the import into the node (FR-SSH-26) are built._

The pilot replays only what the operator enrolled by hand: one manually verified minimum and one archived TS bundle. The next milestone is Jonas's representative request for one node: “Find a verified transition state for node X using this project's method.” The agent prepares and submits the calculations itself, but each submission still passes through the app's review. The local pilot already performs most of this sequence against a loopback stand-in (`prepare_gaussian_job` with `freeze_distance`, `inspect_preoptimization_modes`, `prepare_ts_from_preoptimization`). The proposal moves that sequence onto the Saga helper. The helper's independent checks stay in place, and the operator still owns everything that defines the method.

| Stage | What changes | Boundary that stays |
|---|---|---|
| Bind the request | The agent names node X in the open investigation. The request records X's charge and multiplicity (Q103), the geometry chosen as the starting guess and its source (an existing frame, `start_local_ts_guess` or another notebook tool, Q108), the atom mapping and the adjacent intermediates used. | The agent reads the notebook through its existing tools. It cannot change which method the project uses. |
| Write the guess | The agent writes the guess as a new flat XYZ file in the pilot's `geometries` directory with the existing write toggle. | New files only. Names are flat and the helper refuses anything else (FR-SSH-20). |
| Prepare a fresh parent | New helper operation: run the pinned generator with an operator-enrolled job description (Q106) on that XYZ with `nosub`, in a fresh attempt directory. The helper checks the generated input the way the local pilot does: atom order and coordinates match the XYZ, five steps, the project route and the receiving checkpoint name. It can then apply the single-distance freeze to step 4. The app reviews the exact input, destination and resources. | The generator, job descriptions and wrapper are pinned by digest. The agent can change only the freeze. The wrapper runs at most once per attempt and its Slurm receipt is recorded. |
| Choose a mode | The agent inspects the parent's copied-back output through scoped reads, as `inspect_preoptimization_modes` does locally. The D269 floor applies. | A mode below the floor cannot seed a TS. |
| Prepare the TS child | New helper operation: build the unconstrained TS input from the enrolled TS job description and the selected parent's checkpoint (Q104). It binds the parent attempt, the mode evidence and the checkpoint digest, as the archived replay does now. | Only the parent's own copied-back checkpoint enters the child's submission directory. |
| Follow up | `check_server_job` and `get_prepared_job` as now. The verdict uses the child's own convergence, normal termination and exactly one imaginary mode that matches the step. Automatic verification and the single point are step 2. | A missing receipt still blocks resubmission. |

The operator's limits (Q105) bound how many parents and children one request may start, and the resources of each. Results attach to X as ordinary imported calculations with their provenance (Q107). Scans, IRC, revised angle or torsion constraints, parallel nodes and the single point stay in later steps. Tests follow the existing pattern: the loopback stand-in and the Linux helper tests cover generation, freeze, refusal, a lost reply, a stale or foreign checkpoint, and limits that are reached.

#### Enrolling the project job descriptions and preparing a parent (D271, FR-SSH-24)

The first part of D271 lets the agent prepare and submit the constrained parent. The helper with D271 has a new SHA-256, so update the workstation checkout first, transfer its `src/chembook3d/remote/saga_prepare.py` as in step 2 of the TS acceptance test and reinstall it with the same `install -m 600` command. Then enroll the project's minimum and TS job descriptions by their names in the `jobdescriptions` directory beside the pilot:

```bash
python3 ~/.local/lib/chembook3d/saga_prepare.py enroll-jobs \
  min-go_PBEPBE-GD3MBJ_DZ_singlet_CONVER9.jd ts-go_PBEPBE-GD3MBJ_DZ_singlet_CONVER9.jd
```

The helper prints each name with its SHA-256 and writes `.submit-node.json`, private to the operator, with those digests, the generator's digest, the wrapper pin, the fixed resources, the request limits and a signing key. Running the command again after a job description changes records the new digest and keeps the key. Until then the helper refuses to prepare with the changed file. Restart the keeper as for a bundle replacement: log out of the open HPC sessions, close the app, wait a minute, start the updated checkout and log into Saga with 2FA.

The agent writes its guess as a new XYZ in the pilot's `geometries` directory and calls `prepare_saga_node_parent` with the node's ID, the file name and, for a TS guess, `freeze` (D302): a list of one to four coordinates, each 2, 3 or 4 atom numbers of the XYZ (a bond, an angle or a dihedral), so a concerted TS can hold every bond that forms or breaks. One pair is `freeze: [[i, j]]`; a record stored with `freeze_distance` reads as that one frozen bond. The app takes the node's charge and multiplicity from the notebook and opens a node request. The helper copies the XYZ into a fresh `node-<attempt>` directory, runs the pinned generator there with the enrolled minimum job description and `nosub`, and checks the input as the local pilot does. It requires five linked steps (SP, SP, stability, optimization, frequency), only `%chk`, `%mem` and `%nproc` directives with the attempt's own checkpoint, the XYZ's atoms and coordinates in the first step, checkpoint geometry, guess and basis in the later steps, and the node's charge and multiplicity in every step. It then adds `ModRedundant` to step 4 and writes one `B`, `A` or `D` line ending in `F` per frozen coordinate, in the order given. How the project generator receives the charge and multiplicity is still being confirmed. Whatever the answer, a node whose state does not appear in every generated step is refused before review. The keeper checks the preview again and adds only the digest of the signing key. The app shows the node, its charge and multiplicity, the frozen coordinates with their values in the input's first step (bonds noted when already bonded or far apart, D292), the job description and its digest, the request's limits, the destination and the complete input.

Each submission needs **Submit job** in the app. The helper counts starts per node request before it claims the wrapper and refuses a third parent, and a new preparation after two have started. A lost reply is recovered with `get_prepared_job` on the same attempt. A second parent for the same node passes the returned `request_id`. The app refuses it for another node or after the node's charge or multiplicity changed. When the parent has finished, the agent uses `inspect_preoptimization_modes` on its attempt. The app copies the parent's wrapper log, output and formatted checkpoint through the helper's scoped reads, keeps their Saga modification times and inspects them exactly as the local pilot does: five normally terminated steps with the approved routes, the converged frozen geometry, the frequency geometry and each imaginary mode's motion along every frozen bond, with the D269 floor (D302c). A mode is eligible when it meets the floor on at least one frozen bond; with no frozen bond, when it changes a frozen angle or dihedral above the printed rounding (A202). `prepare_ts_from_preoptimization` with an eligible mode and the inspected output digest then prepares the child (1 node, 40 cores, 24 h). The app checks the formatted checkpoint against the frequency geometry and the node's charge and multiplicity, and sends its digest. The helper refuses unless the parent belongs to the same request, was constrained and submitted with a Slurm receipt, and its copied-back output and checkpoint still have the reviewed digests. It runs the generator with the enrolled TS job description on the parent's copy of the XYZ under the name `<parent>-ts`, checks the node's charge and multiplicity in all five steps, keeps steps 4 and 5 with their Link1 separator and checks that both read the receiving checkpoint `<parent>-ts`. The workstation checks the child as it checks an archived bundle. The review shows the parent attempt and Slurm job, the mode with its frequency, projection, alignment and bond share, the parent output and checkpoint digests and the job description. At submission the helper reads the parent's checkpoint again and stages exactly those bytes as `<parent>-ts.fchk.gz` beside the child. A changed checkpoint blocks the submission, and a request starts at most 2 children. The helper and the keeper changed with D302 (keeper protocol 15): reinstall `saga_prepare.py` as above, log out of Saga, close the app and start it again.

Each parent names its seed (D271f): `prepare_saga_node_parent` requires the frame, calculation or guess tool the agent used and why, and takes the seed calculation, the adjacent nodes and an atom mapping when there are any. The review of the parent shows the seed, and the review of its TS child shows the parent's seed. When a parent or child has finished, `import_saga_node_result` on its attempt imports the output into the node of the request (D271e, FR-SSH-26). The app copies the wrapper log and output through the helper's scoped reads, keeps their Saga modification times and refuses unless the log names the attempt's Slurm job, reports it completed with a normally terminated output copied home, and the output dates from the run. With `preview` it answers with the ordinary import plan and writes nothing. The import is otherwise the ordinary one, with the same choices; by default the TS child continues the parent's geometry on the node, and `create_derived` makes a derived node instead. The notes of every new calculation name the node request, the seed, the attempt and its Slurm job, for a child the parent attempt, its Slurm job and the mode, and the job description. A constrained parent's notes say it is a TS guess; a TS child or unconstrained minimum gets the app's check as the next note (D272d–e, below). An attempt imports once while its calculations exist.

For the first live check, use a test investigation with an HCN ⇌ HNC TS node set to charge 0 and multiplicity 1. Ask the agent to write the HCN guess above as a new XYZ in the geometries directory, prepare the parent with atoms 2 and 3 frozen and stop after preparation. Compare the input with the operator's manual HCN parent, then choose **Refuse** in the review. Choose **Submit job** only for a live calculation with the displayed allocation.

### Toward a node completed on its own (D272)

_Proposed 2026-11-28 after Jonas's goal: "The overarching goal is to have the agent able to complete nodes completely on its own. We should work towards that." Jonas answered Q109–Q115 on 2026-11-29 (D272): the recommended options, except that the app checks Saga every 30 minutes. Part (1), following jobs, is built (FR-SSH-27), part (2), verification and the single point (FR-SSH-28), and part (3), failures and one retry (FR-SSH-29); the standing budget is not built yet._

With D271 the agent can prepare a parent, choose a mode, prepare the TS child and import both into the node. Four things still need Jonas for every node:

| Gap | Today | Proposal |
|---|---|---|
| Submission | Every Saga submission waits for **Submit job** in the app (D271c). | A standing budget under "Work on its own", by default 4 jobs at once and 4,000 core-hours (Q109, Q110). The operator sets it on Saga, the helper enforces it independently of the app, and the app shows each submission with a way to stop. |
| Following jobs | The agent checks on demand (`check_server_job`, Q102). Keep going (D231) waits only for local jobs and cloud sessions. | While the app is open and the keeper's Saga login is live, the app checks the agent's Saga jobs every 30 minutes, imports what finished, and wakes Claude when a job ends or fails (Q115). |
| Verification | The TS stays "not yet verified" after import (D271e). Minimum nodes have no verdict. | The app marks a TS or minimum verified from fixed criteria and records the evidence (Q112, Q113). |
| Completing the node | No single point on Saga, and only the minimum and TS job descriptions are enrolled. | Enroll the project single-point job description and run it on the verified geometry (Q114). After a failure, a bounded retry with the same method (Q111, with the log markers of Q100). |

**What stays as it is.** Saga still needs Jonas's 2FA login in the keeper. When that session drops, the agent pauses until he logs in again, and nothing tries to avoid the login. The method stays the operator's: only enrolled job descriptions by digest, fixed resources, and no route edits. A missing Slurm receipt still blocks resubmission, and a cancellation stops the node. The agent still writes only new files where the write toggle allows it (D126). Turning "Work on its own" off, closing the app or opening another investigation stops new submissions; jobs already running on Saga continue.

**Following jobs, as built (D272g, FR-SSH-27).** Each node attempt the helper reports submitted is followed: the app writes `saga-watch/<attempt>.json` in its config folder. While the app is open, "Work on its own" is on for the attempt's investigation and the keeper holds the Saga login, the app looks at each followed attempt 30 minutes after its submission and every 30 minutes after that. A look is status reads only: `node_status` for the receipt, then a listing of the attempt's submission folder and a read of its wrapper log through the pilot's scoped reads. No log yet means queued; a start line means running. A completed job with a normally terminated output copied home is imported into the node exactly as `import_saga_node_result` imports it (D271e), with the same provenance; a wall-time stop, a cancellation, an abnormal end, a log that does not name the job, or no end within 7 days after its wall time could have passed (D322b) is only reported, with the log line, and nothing is resubmitted. Claude's stop check (D231) waits without waking Claude while only followed Saga jobs run, and wakes it once when one ends, with what the app saw and imported; a job that ended while no turn was ending is told at the next stop. With no login the app looks at nothing and the Claude panel says it is paused until Jonas logs in again. The watcher's keeper requests are marked so they do not count as use of the login, which still ends after its idle time (A69). The keeper protocol changed (9), the helper did not: after pulling, log out of Saga, close the app and start it again. The Stop hook the panel writes has a timeout of 24 days, longer than any job seen to end takes (at most 21 days); some Claude Code versions end a hook at once when its limit is above 24.8 days (D322b). Each stop check waits at most 45 minutes and the hook asks again. While it waits, Jonas can still write to Claude in the panel: any key he types there, or Esc, ends the wait and the turn, so what he wrote reaches Claude; the panel says how many Saga jobs it follows and when it looks next.

**Verification and the single point, as built (D272d–f, FR-SSH-28).** The app checks each finished TS child and unconstrained parent as it imports it, on the bytes it imports, and adds the verdict, with the time it was checked, to the new calculations' notes; `saga-node-imports/<attempt>.json` keeps it with the output's SHA-256. A TS is verified when every step of the child terminated normally, its TS optimization converged with nothing constrained, the frequency step has exactly one imaginary frequency and that mode passes the D269 floor (alignment 0.5, bond share 0.25) on at least one bond the parent froze (D302d; with no frozen bond, the A202 rule for a frozen angle or dihedral), and the verdict reports every frozen bond. For a step that changes several bonds, the agent names them with `bonds` when it prepares the child, or later with `verify_saga_node_result`: the bonds named as forming must shorten while those breaking lengthen, or all the other way round. Under D273, when at least two named bonds carry a change, a further bond with a change needs only to move, with a bond share of at least 0.1 and its stretch above the printed rounding: in a 1,2-shift the migrating atom moves mostly across the bond that breaks. A further bond named without a change, or with the only change, must pass the floor as well. The verdict records each bond's rule (`D269` or `direction`). Named bonds only add checks; the frozen bonds are always reported. A minimum is verified with no imaginary frequency. With one, the verdict gives the frequency geometry displaced 0.1 Å along that mode for the atom moving most; the agent writes it as a new XYZ and runs one more unconstrained parent from it, and if that one has an imaginary frequency too, it reports and stops the node. A constrained parent is a TS guess and gets no verdict. Under D280 the agent also compares an imported minimum with its guess: one whose bonds formed or broke slipped into another structure and is not the node, whatever this verdict says. It then tries once more from the guess moved away from that structure, and after a second slip runs one relaxed scan of the changed coordinate to show whether such a minimum exists, then stops. This rule is in the agent's guide only; the verdict itself is unchanged. `verify_saga_node_result` checks again from the output as it is on Saga then, and its verdict replaces the one recorded.

`prepare_saga_node_sp` prepares the single point of a verified TS or minimum, and only from the output that was verified. The app copies the job's wrapper log, output and formatted checkpoint, checks that the output's digest is the verified one, that the wrapper copied the checkpoint back during the job, and that the checkpoint holds the frequency geometry in the node's charge and multiplicity. The helper checks the source belongs to the same node request and is a TS child or unconstrained parent with a Slurm receipt, and that its copied-back output and checkpoint still have those digests. It writes the checkpoint's geometry as `<source>-sp.xyz` in a fresh `node-<attempt>` directory and runs the pinned generator there with the enrolled single-point job description and `nosub`. Its first step starts from those coordinates with the job description's own basis, never `ChkBasis`. Under D274 it may instead read them with `Geom=Check` (and the guess with `Guess=Read`), still with its own basis: the helper then stages the verified job's own copied-back checkpoint beside the input as `<source>-sp.fchk.gz` when it submits, after checking its digest again, as it stages a TS child's start checkpoint. The helper checks that every step has the node's charge and multiplicity, that the first step has the checkpoint's atoms and coordinates or reads them from the staged checkpoint, that later steps use `ChkBasis`, `Geom=Check` and `Guess=Read`, and that no step optimizes, computes frequencies, runs an IRC, scan or dynamics. The review names the verified source, its verdict and digests, and the job description; a node request starts at most 2 single points, each with **Submit job**. The single point imports into the node with its source. Its notes say whether the job description has a stability step, or, with the staged checkpoint, that its first step read the verified wavefunction as its guess; otherwise its SCF starts afresh and they ask to check that the solution is the same state.

The helper's SHA-256 changes again with D274 (a single point reading the staged checkpoint): transfer and reinstall `saga_prepare.py` with the same `install -m 600` command, log out of Saga and restart the app. The enrollment stays as it is.

The helper's SHA-256 changes with D272f, so update the workstation checkout, transfer its `src/chembook3d/remote/saga_prepare.py` and reinstall it with the same `install -m 600` command. Then enroll the single-point job description beside the other two, by its name in the `jobdescriptions` directory:

```bash
python3 ~/.local/lib/chembook3d/saga_prepare.py enroll-jobs \
  min-go_PBEPBE-GD3MBJ_DZ_singlet_CONVER9.jd ts-go_PBEPBE-GD3MBJ_DZ_singlet_CONVER9.jd \
  sp_PBEPBE-GD3MBJ_QZ_singlet.jd
```

The helper prints the three names with their digests and keeps the signing key; an enrollment without the third name stays valid, and `prepare_saga_node_sp` is refused until it is there. Restart the keeper as above. For the first live single point, run the generator once by hand with `nosub` on a copy of the water XYZ in a scratch directory, and compare its input with the helper's preview before choosing **Submit job**: this is the validation the job description table below still lists for `sp_PBEPBE-GD3MBJ_QZ_singlet.jd`. The check above assumes the single-point job description's first step starts from the XYZ, or reads the geometry from the staged checkpoint (D274), with its own basis, and its later steps read the checkpoint; a description that differs is refused before review.

**Failures and one retry, as built (D272c, FR-SSH-29, A197).** When a followed job ends without importing, the app asks the helper what ended it (`get_saga_node_failure`, status reads only). The helper reads the attempt's wrapper log and copied-back output on Saga and classifies the ending by public Slurm and Gaussian 16 markers, since Q100's markers are still open: a Slurm time-limit cancellation is a wall-time stop (`wall_time_no_output` when the output was not copied home), any other cancellation is a cancellation, "Optimization stopped" followed by an error termination in the optimization step itself is an unconverged optimization, an error termination in `l502` or after "Convergence failure" an SCF failure, and any other error termination, an `oom_kill` line or an output that stops early a crash. Claude is told the class with its marker line and whether one retry is allowed. `retry_saga_node_job` prepares it, only after a wall-time stop with its output or an unconverged optimization (a single point after a wall-time stop, with or without output). The helper classifies the job again itself, and the restart geometry comes from the job's own files, never from the agent: a parent starts from its optimization step's last point, or from its own XYZ when it stopped before the optimization, through the generator with the same job description and freeze; a TS child keeps its input and stages its own formatted checkpoint, which the wrapper must have copied back, must differ from the staged start checkpoint and must hold that last point; a single point is resubmitted unchanged. It refuses after a cancellation, an SCF failure, a crash, without a Slurm receipt, a second time, for a retry, and when the operator enrolled another job description since the job ran (a different method, D266). A retry is not counted toward the request's 2 parents, 2 children and 2 single points, so a request starts at most those plus one retry of each. Its review and its imported notes start by saying it is a retry, of which job and why. Until D272a every retry still needs **Submit job**. The helper's SHA-256 changes again: transfer and reinstall `saga_prepare.py` as above, then log out of Saga, close the app and start it again; the enrollment stays as it is. The first live unconverged TS child shows whether Gaussian's checkpoint holds the last printed point; if it does not, the retry is refused, which is the safe direction.

**A wall-time stop with no output copied back (A220, FR-SSH-45).** On 2026-12-04 a relaxed scan ran its 24 h and Slurm cancelled it "DUE TO TIME LIMIT"; the wrapper copied no `.out` back, so the job was classed `wall_time_no_output` and its node stopped, although its run directory in scratch still held converged points past a clear top. Now, when the helper classes such an ending, it copies the run directory's `.out` itself into the attempt's own folder, once, as the wrapper's copy-back would have: the run directory comes from the attempt's own wrapper log (`Work space:` with the job's ID and name), must lie under the enrolled scratch root (`enroll-scratch`) with no symbolic link on its path, and the copy is written as a D303 snapshot (`salvage/<stem>-<n>.out` and its record, purpose `time_limit`, 64 MiB, 5 per attempt). The job has ended, so this "time-limit copy" asks no one and is not a D303 exception. The job is then a wall-time stop with its output (`wall_time`), the evidence names the copy, and D272c applies as before: one retry from the copy's last point. A relaxed scan whose copy already has a top by the D277b shape rules is not retried: the node goes on with the scan top read from the copy, as from a salvage snapshot. Without an enrolled scratch root the class stays `wall_time_no_output`, and the evidence says that `enroll-scratch` would let the output come back. The helper's SHA-256 changes: transfer and reinstall `saga_prepare.py`.

**Standing budget and unattended submission, as built (D272a–b, FR-SSH-30, A198).** The operator sets the budget on Saga, after `enroll-jobs`:

```
python3 ~/.local/lib/chembook3d/saga_prepare.py set-budget 4 4000
```

The two numbers are the jobs at once and the core-hours in total, by default 4 and 4,000. Running the command again renews the budget. The ledger keeps its lines and gains a renewal line, and jobs still in flight carry over with what is left of their allocation. This is Chembook's own limit, not the Sigma2 quota of the project. A node job holds its whole allocation of 40 cores × 24 h = 960 core-hours while it is pending or running. After it ends it counts 40 cores × its elapsed hours, rounded up. The helper reads the times from `sacct -j <id> -X -n -P -o State,Start,End`, then `squeue`, then the wrapper log. When none can tell, the job stays in flight at its full allocation. Once a budget is set, every node submission is charged to it and refused past it. The refusal says what is spent and left and gives the exact `set-budget` command, and the agent stops and reports it. In the app, the warning of "Work on its own" has a second tick box beside the cloud one: *Also submit Saga node jobs without asking, within the standing budget set on Saga*. It can be ticked only on the page, never by an MCP tool. It is kept in memory only and cleared when the switch is turned off or the app restarts. While it is ticked and a budget is set (the app reads it through the keeper, `get_saga_budget`), the agent's **Submit job** of a Saga node attempt goes without the dialog; without a budget the dialog shows as before. The D271c counts per request stay. The panel lists each such job with a **Stop**, which only the page can press. Stop has the helper run `scancel` on that attempt's own Slurm job ID, after writing a stopped marker, so the job is classed as cancelled and never retried. The helper's SHA-256 changes again, and the keeper's protocol is 10. Transfer and reinstall `saga_prepare.py` as above, run `set-budget` once, then log out of Saga, close the app and start it again. The enrollment stays as it is. Jonas merges this part after one live run of the D271 flow (#302–#304), since it removes the click.

**Build order.** (1) The watcher, automatic import and wake (Q115). (2) Verification and the single point (Q112–Q114). (3) Failure classification and retries (Q100, Q111). (4) The standing budget (Q109, Q110), last, because it removes the click and should follow live tests of (1)–(3). Each part keeps the loopback stand-in and Linux helper tests, and each needs a reinstall of the helper on Saga when its SHA-256 changes. Scans, IRC, revised angle or torsion constraints and reaction-wide sets stay in later steps.

### A relaxed scan for difficult transition states (proposal, Q117–Q120)

_Proposed 2026-11-30 after Jonas: "I think the agent should be able to try a relaxed scan in difficult cases. This would use the minimum job, and then the agent can add the constraints afterwards by editing the input file." IRC stays deferred; the mode check (D269, D273) is enough for now. Jonas answered Q117–Q120 the same day (D277): the recommended options, except that the agent may also scan and hold angles and dihedrals. Built in three parts: the scan (#321), the top and its TS child, then the continuation, reversal and retry._

A frozen parent (D271) needs a good guess for the length of the bond that changes. When the mode check finds no usable mode, or the agent has no good guess, a relaxed scan along that bond finds the top of the path instead. Jonas's own practice on the Ru systems is the model: ten steps of 0.025 Å along one bond, outward and inward from the minimum, a second job that continues from the last point when the first did not pass the top, and then the project TS job description started from the coordinates of the top point.

| Stage | Proposal | Boundary that stays |
|---|---|---|
| Write the scan (Q117) | New helper operation `prepare_node_scan`. The agent gives the starting XYZ with its seed (D271f), the scanned coordinate (a bond, an angle or a dihedral by its atoms), the number of steps and the step size, signed for the direction, and at most two further bonds, angles or dihedrals to hold fixed. The helper runs the pinned generator with the enrolled minimum job description and `nosub`, checks the input as for a parent, then writes the constraint lines itself: `ModRedundant` added to the optimization keyword of step 4, `B`, `A` or `D` with `S n d` for the scan (for example `B i j S n d`) and `F` for each held coordinate. It drops step 5, since frequencies at the last scan point say nothing about the top. | Only the minimum job description, by digest; no other route change; the agent never edits the input text. The fixed resources of every node job (1 node, 40 cores, 24 h). |
| Limits (Q120) | At most 10 steps per scan. A bond takes steps of 0.01–0.10 Å and stays between 0.8 and 4.0 Å at both ends; an angle takes steps of 1–15° and stays between 30° and 179°; a dihedral takes steps of 1–30° and turns at most 360° (A202). | The helper refuses anything else. The standing budget (D272a–b) charges a scan like any node job. |
| Follow and import | The watcher (D272g) follows a scan like a parent. It imports into the node as an ordinary Gaussian scan calculation, with its points and energies (D101, D135, D157), and notes that it is a TS guess. A scan gets no verdict. | Status reads and scoped reads only. |
| Top of the scan (Q118) | The helper, not the agent, reads the scan's copied-back output and takes the converged point with the highest energy. When it lies between two lower converged points, a new operation writes its coordinates as `<scan>-top.xyz` and prepares a TS child from them with the enrolled TS job description, keeping all five steps (the TS optimization computes its own force constants). The child's review shows the scan, the point, its energy and the curve. When the top lies at an end, there is no child, and the agent may run a second scan that continues from the last point in the same direction. A scan can climb and then drop suddenly when the structure falls into a better conformer. The helper splits the scan at such a drop, an obvious discontinuity judged against the scan's own steps rather than a fixed size: the energy falls while the structure jumps far more than in the other steps, or the agent names the step with its reason (A202), and a top counts only inside one part, so the climb before the drop never gives a child. After the drop, if the scan climbs again to a top, that top gives the child; if it keeps climbing, the next scan continues outward; if it falls, the next scan is reversed: it starts from the first point after the drop and steps back toward the start, and its top gives the child. | The child is verified after it runs exactly as other children (D272d, D273), with the scanned bond in the place of the frozen bond; for a scanned angle or dihedral, the mode must change that coordinate, and named bonds are checked as usual (A202). |
| Counts (Q119) | A scan is its own kind: at most 2 per node request (outward and inward, or a continuation), beside the 2 parents, 2 children and 2 single points. A child from a scan top is one of the request's 2 children. | D271c per-request counts and the budget, as now. |

**As built, parts 1 and 2 (FR-SSH-31, A202, A203).** `prepare_saga_node_scan` writes the scan; the watcher imports it onto the node, beside the node's geometry when it ends elsewhere (A203). `prepare_saga_scan_top` sends the helper the digest of the scan's copied-back output. The helper reads each converged point's SCF energy and coordinates, aligns each step's two structures on all atoms (quaternion RMSD, no NumPy on Saga) and marks a step as a drop when the energy falls and its RMSD is at least 3 times the median of the other steps, or when the agent names it. It writes `<scan>-top.xyz` and the TS child from all five steps of the enrolled TS job description, without a checkpoint; the keeper computes the parts and the top again from the points. When there is no top it says how the scan ends instead. The child counts as one of the request's 2 TS children, is verified with the scanned bond as the frozen bond (an angle or dihedral by its change along the mode), and imports as continuing the scan, so the node's geometry becomes the TS (A203). **As built, part 3 (A204).** `prepare_saga_scan_next` continues a scan that climbs to its end from its last converged point, or reverses one that falls after a drop from the first point after its last drop, with the same coordinate, step size (negated to reverse) and held coordinates; the helper reads the point from the scan's output and the keeper checks the shape and the starting point again. It is the request's second scan. A TS child from a reversal that drops again is refused. A scan stopped at its wall time or by an unconverged point is retried once with `retry_saga_node_job`, from its last converged point with the steps it has left. The helper's SHA-256 changes with every part and the keeper's protocol is 11: reinstall `saga_prepare.py` once after the last part, with the same `install -m 600` command, then log out of Saga, close the app and start it again. The enrollment stays as it is.

**Failures.** The D272c classes apply. A scan stopped by wall time, or with an unconverged point, gets its one retry as a continuation from its last converged point with the steps it has left and the same held bonds; points before it are kept. A scan that failed in another way stops the node, as for a parent.

**What it costs.** On the project's larger systems a ten-step scan fits within one 24 h job, so 2 scans and the TS child add at most about 2,900 core-hours to a node in the worst case (each job holds 960 core-hours while it runs). The default budget of 4,000 core-hours (D272b) still covers one difficult node with its single point.

**Tests.** As for D271 and D272: the loopback stand-in and the Linux helper tests cover writing the constraint lines, every refused limit, a top at an end, a continuation, a drop followed by a climb, by a further climb to the end and by a fall with its reversal, and a top read from a synthetic scan output (`tests/gaussian_text.py`).

### Adjustable job settings and login time (D278)

_Proposed 2026-11-30 after Jonas: "I want to add the idle time a setting in the app. Also, I want to be able to set all the parametres like cores, wall time and so on with saga helper commands on saga." Today every node job asks for 1 node, 40 cores and 24 h (`RESOURCES` in the helper, pinned by `enroll-jobs`, checked again by the keeper and the app), and the keeper logs out after 24 h without use (A69, `IDLE_LIMIT`). Jonas answered Q121–Q124 the same day with the recommended option on each (D278, details A205)._

**Job settings on Saga.** The operator sets them with a helper command, like the budget. The agent has no operation that writes them, the app's Saga file access cannot reach the private control files, and every check that is fixed today stays, with the operator's values in place of the constants.

```
python3 ~/.local/lib/chembook3d/saga_prepare.py set-resources 1 40 24
python3 ~/.local/lib/chembook3d/saga_prepare.py set-resources scan 1 40 48
python3 ~/.local/lib/chembook3d/saga_prepare.py set-resources scan default
python3 ~/.local/lib/chembook3d/saga_prepare.py set-resources
```

The numbers are nodes, cores per node and wall time in hours, passed to the wrapper as `-n`, `-c` and `-t`. The first line sets every node job; the second gives one kind (parent, child, sp or scan) its own (Q122); the third drops that again; the last prints what is set.

| Part | Proposal | Boundary that stays |
|---|---|---|
| What can be set (Q121) | Nodes, cores per node and wall time, the three options the wrapper takes today. The wrapper already writes `%nprocshared` and `%mem` into its run copy of the input from what it is given (05 §9, startup log evidence), so the enrolled job descriptions need no edit when the cores change. Memory or a partition come later, once Jonas names the wrapper's options for them. | The helper refuses values outside 1–4 nodes, 1–64 cores per node and 1–168 h (Saga's normal job type allows at most 7 days). Slurm stays the last check: a request a partition cannot hold is a definite rejection, as now. |
| Where they live | A private `.node-resources.json` beside the enrollment, apart from `enroll-jobs`, so changing them needs no re-enrollment and an enrollment that pinned 1/40/24 stays valid. Without the file every job keeps 1 node, 40 cores, 24 h. | Operator-only command, run in his own shell on Saga. |
| Who chooses (Q123) | Only the operator. The agent reads the current values with the budget and sees them in each preparation's reply. | No MCP tool or helper operation changes them. |
| Pinned per attempt | Each preparation records the values in force when it was prepared. Review shows them as it shows 1 node, 40 cores, 24 h today. The keeper signs them in the submit request, and the helper refuses a submit whose values differ from the attempt's record. A change applies to new preparations only; prepared and running jobs keep theirs. A retry (D272c) takes the values in force when it is prepared, so raising the wall time after a wall-time stop gives the retry the longer time. | Same signature and claim as now. The keeper and the app check that the reply's values are inside the helper's bounds, in place of comparing with 1/40/24. |
| Budget | A job holds nodes × cores × hours of its own record while pending or running and counts nodes × cores × its elapsed hours after it ends, as A198 counts today with 40 × 24. `set-budget` still needs at least one allocation, now the largest of the current settings. | The budget check stays in the submission lock on Saga. |
| The D266 pilot | The older pilot operations (enrolled minimum, archived TS bundle) keep 1 node, 40 cores, 24 h. | Unchanged. |

**Login time in the app (Q124).** A setting beside the server list: *Log out of a server after __ hours without use*, 1–72 h, by default 24 (A69). It applies to every server the keeper holds. The keeper reads it from the app's settings at each idle check, so a change applies to a live login without logging out or restarting. It is set only on the page, never by an MCP tool, so the agent cannot lengthen its own login. What counts as use stays as A69 and D272g describe it.

**Build.** Two PRs. (1) The login time: the setting, the keeper reading it, the settings page. (2) The job settings: `set-resources`, the record and signature, the budget allocation per job, the keeper and app checks, the review and panel text. The helper needs one reinstall after PR 2; with no `set-resources` run, Saga jobs behave exactly as now.

**Tests.** The loopback stand-in and the Linux helper tests: every bound refused, a kind's own values and their removal, a submit refused when its values differ from the attempt's, a preparation made before a change submitted with its own values, a retry taking new values, the budget charging a 20-core and a 48 h job, and the keeper picking up a changed login time.

**As built (FR-SSH-32, FR-SSH-33).** PR #325: Settings, Servers, *Log out after* (`idle_hours`), read by the keeper from `settings.json` at each idle check. PR #326: `set-resources` as above, with `set-resources` alone printing each kind's values and core-hours; it warns when the standing budget is below the largest allocation. `get_saga_budget` returns the values per kind (`resources`) and the Claude panel's budget line shows them. A helper installed before #326 keeps working (its previews read as 1/40/24); the operator reinstalls it once to use `set-resources`, then logs out of Saga and in again so the keeper (protocol 12) restarts.

### Testing access on Saga (Q101)

Sigma2 documents SSH connection reuse after interactive 2FA and user installation of software in a home or project area. OpenSSH registers a named subsystem in the server configuration. Installing a helper file in a user's home directory does not register it as a subsystem. The published guidance establishes neither an installed Chembook subsystem nor an isolated agent identity on Saga. [Sigma2 2FA](https://documentation.sigma2.no/getting_help/two_factor_authentication.html) · [User software](https://documentation.sigma2.no/software/userinstallsw.html) · [OpenSSH Subsystem](https://man.openbsd.org/sshd_config#Subsystem)

The alternative under investigation is a one-shot helper. The trusted desktop component would select one fixed executable and pass named requests on standard input. In the loopback test, a file-transfer channel stays open on the same authenticated connection while four requests reach the probe over SSH exec channels. The stand-in maps the fixed launcher to the local Python interpreter. Only the capabilities request succeeds. A separate test exercises the installed pilot and verifies that a missing subsystem produces an error without a shell fallback.

**First live check.** As the user, place the reviewed repository file `scripts/hpc_capability_probe.py` at `~/.local/lib/chembook3d/hpc_capability_probe.py` on Saga using your usual file transfer. Choose a fresh destination outside the agent's writable directories. The file needs read permission for your account and Python 3. From your own logged-in terminal run:

```sh
printf '%s\n' '{"operation":"capabilities"}' | python3 -I "$HOME/.local/lib/chembook3d/hpc_capability_probe.py"
printf '%s\n' '{"operation":"submit"}' | python3 -I "$HOME/.local/lib/chembook3d/hpc_capability_probe.py"
```

Expect `chembook3d-probe-v1` and a list containing only `capabilities` for the first request. The second should print `Unsupported request` and exit with status 1. The probe only reads stdin and writes the reply. These checks establish interpreter availability, file placement and request handling in an interactive login.

Jonas ran the capabilities request in an interactive SSH login on Saga and reported `{"ok":true,"protocol":"chembook3d-probe-v1","operations":["capabilities"]}`. A subsequent `submit` request returned `ok: false`. The process exit status was not reported.

**Second live check.** Test the same fixed launcher through an ordinary non-interactive SSH exec channel. For example, from an interactive PowerShell window, substitute your Saga login for `USERNAME` and use the actual uploaded path:

```powershell
'{"operation":"capabilities"}' | ssh -T USERNAME@saga.sigma2.no 'python3 -I .local/lib/chembook3d/hpc_capability_probe.py'
```

Jonas confirmed this separate SSH client prompted for 2FA and returned `ok: true` on Saga. This establishes that an ordinary SSH exec channel can launch the probe under his account.

**Third live check.** Put the reviewed probe at the fixed path `~/.local/lib/chembook3d/hpc_capability_probe.py` on Saga. If the uploaded copy is elsewhere, run the following from its directory in your Saga terminal:

```sh
mkdir -p ~/.local/lib/chembook3d
cp -n hpc_capability_probe.py ~/.local/lib/chembook3d/
```

On the workstation, update the testing branch with `git pull --ff-only`. Open Chembook from this checkout (`uv run chembook3d`) and log in to Saga in its HPC tab. With the tab connected, use a second local terminal in the same checkout and app configuration:

```text
uv run chembook3d saga-probe
```

The command asks the existing keeper to perform one capability check on its authenticated connection. It accepts an optional saved server ID (default `saga`). The fixed launcher checks the uploaded file against the reviewed digest and runs the verified bytes. The expected result is `chembook3d-probe-v1` without a further authentication prompt. This user diagnostic is available from the CLI. The separate preparation test below uses the notebook agent. Submission is available in the loopback pilot.

An older keeper reports an unknown operation. At a convenient time, log out all its saved HPC sessions, allow at least a minute for the empty keeper to exit, then log in from the updated checkout. Count any 2FA at that login separately from the probe. The diagnostic never opens, replaces or closes an SSH login.

**Saga result.** The first CLI attempt reached an older keeper and stopped locally. After following the reconnect procedure, Jonas reported `ok: true` from `chembook3d saga-probe`. The updated keeper ran the fixed helper over the existing authenticated SSH connection. The probe exercised no Slurm operations.

**Before live job submission**, verify the installed helper enforces the enrolled file scopes and that all agent paths to job inputs, results and imports use its named operations. The helper, scripts, job descriptions, dependencies and authorization records stay outside the agent's writable directory.

### Saga wrapper example

#### Agent file access through the Saga helper (D266, Q101)

Jonas confirmed that the desktop keeper is trusted. It reuses the operator's authenticated connection and controls the user-facing write permission. The notebook agent can request named operations. Saga independently checks each operation, its arguments and its file scope against the operator's enrollment. The operator's own terminal, import and XYZ export continue to use the interactive connection.

The keeper reads the enrollment marker, then sends file requests to the pinned helper. Directory listings use `list_files`. File inspection, summaries and import use `read_file`, which returns bounded portions of a file. New-file writes use `create_xyz` and require the write toggle in the desktop app. The helper limits creation to a fresh XYZ filename directly under `geometries/`. A missing, mismatched or refusing helper ends the agent operation.

**Updating an existing enrollment.** Update the workstation checkout and transfer its `src/chembook3d/remote/saga_prepare.py` to `~/saga_prepare.py` on Saga. Run `install -m 600 -- ~/saga_prepare.py ~/.local/lib/chembook3d/saga_prepare.py` in the Saga terminal to replace just the helper. This preserves the enrolled reference and the earlier preparation receipt. At a convenient time, log out of the older Chembook HPC sessions, close the app, wait at least a minute for the keeper to exit, then start the updated app and log in. For acceptance, repeat the directory and direct-read checks below and use a fresh XYZ name for the write check. The preparation and file-scope checks in the following subsection were performed with the earlier desktop file checks.

After the helper update, Jonas reported that the notebook agent listed the existing preparation directory and found all four expected files, including the 39,735-byte Gaussian input. From his Saga terminal, Jonas then asked the installed helper directly to list the sibling job-description directory. The helper returned `{"ok": false, "error": "This path is outside the enrolled pilot directory."}` and exited with status 1. This verifies that Saga enforces the directory boundary for listing independently of the desktop keeper.

With writes enabled on the same Saga login, Jonas reported that the updated helper created `geometries/helper-write-check.xyz` (36 bytes). The same text sent to `helper-write-check.xyz` at the pilot root was refused with HTTP 409 because creation is limited to the geometries directory. A request for `geometries/helper-write-check.txt` was refused with HTTP 409 because only flat, named XYZ files are allowed. Jonas then reported that `read_server_file` returned the expected third line, `He 0.0 0.0 0.0`, from that XYZ. Reading the master job description through the same agent tool returned HTTP 409 with the message `This path is outside the pilot's approved results directory.` That refusal came from the keeper's path check. The separate terminal test above exercised the cluster helper directly.

#### Reproducing a verified minimum through the agent

1. On the workstation, update the testing checkout with `git pull --ff-only`. Log out older Chembook HPC sessions at a convenient time, allow at least a minute for the keeper to exit and restart Chembook from the updated checkout with `uv run chembook3d`.
2. Transfer `src/chembook3d/remote/saga_prepare.py` from this checkout to `~/saga_prepare.py` using the operator's usual transfer method. In a **Saga terminal**, change to the successful `min-test-…` directory beneath the project pilot. Run `python3 ~/saga_prepare.py setup "$PWD/NAME.inp"`, replacing `NAME.inp` with the generated filename. Compare the printed SHA-256 with the digest of the manual run. Setup enrolls the sibling XYZ, the fixed minimum job description in the project's `jobdescriptions` directory, the generator in `~/tools/scripts` and the original input digest. It installs the helper and its configuration in `~/.local/lib/chembook3d`. The operator is responsible for the generator and its shell and Java dependencies and keeps them outside agent-writable locations.
3. In Chembook, open an investigation and log in to Saga in the HPC tab. Ask the notebook agent to use `prepare_saga_minimum` on Saga and report the input name, directory and SHA-256. The server ID is the only tool argument. The keeper supplies the fixed launcher and the helper supplies the generator arguments, including `nosub`. The acceptance criterion is an input in a new `prepare-…` directory whose full SHA-256 equals the digest printed during setup. Repeating the request should return the same directory and digest.

On 2026-11-26 Jonas reported that the first live agent request produced the expected input in a new `prepare-…` directory on Saga. Its full SHA-256 matched the enrolled manual input. The agent reported using `nosub` and submitting no job. A second tool call on the same enrollment returned the original preparation directory and the same SHA-256. The agent again reported no submission.

In a separate live check, `list_server_files` listed the four files in that preparation directory, including the 39,735-byte Gaussian input. Listing the sibling `jobdescriptions` directory returned HTTP 409 with the message “This path is outside the pilot's approved results directory.” Jonas then requested one line with `read_server_file` from each of two job descriptions. Reading the wrapper’s copy inside the preparation directory succeeded. Reading the master job description by its full path returned the same HTTP 409 refusal.

Once enrolled, the notebook agent can read files inside the pilot. With the app's write toggle enabled it can create new, safely named XYZ files directly in `geometries/`. The preparation uses only the exact XYZ selected during setup. Manual terminal, import and export actions continue to use the user's chosen location.

With the write toggle off, Jonas reported that all three live `write_server_file` calls returned HTTP 409 (“Writing is off on Saga”). The calls targeted a new XYZ in `geometries/`, an XYZ at the pilot root and a text file in `geometries/`. No files were created. After enabling writes, Jonas reported that the same three calls created only `geometries/write-scope-test.xyz`. A subsequent listing confirmed the file at 37 bytes. The XYZ at the pilot root returned HTTP 409 because creation is limited to the geometries directory. The text file inside that directory returned HTTP 409 because only flat, named XYZ files are allowed.

The helper records its attempt in the operator's home before it runs the wrapper. After a lost reply, repeat the same request. A completed attempt returns the checked input. If an attempt is incomplete or differs from the reference, inspect its directory and wrapper logs on Saga. Running setup again deliberately enrolls a fresh attempt. A missing or changed helper requires a matching copy from the workstation checkout.

#### Project job descriptions

Jonas identified three project job descriptions in one directory on Saga and created a sibling directory named `chembook3d-pilot` in his project area for calculation files. The intended write scope is that pilot directory and its children. The generator scripts and job descriptions stay outside it. Use a fresh child directory for each preparation so an existing input cannot be mistaken for new output.

| Job description | Purpose | Pilot coverage |
|---|---|---|
| `min-go_PBEPBE-GD3MBJ_DZ_singlet_CONVER9.jd` | Ordinary geometry optimization to a minimum | Jonas ran the generator with `nosub` in a fresh pilot directory on Saga. The generated input was 39,735 bytes with four Link1 separators. |
| `ts-go_PBEPBE-GD3MBJ_DZ_singlet_CONVER9.jd` | Transition-state geometry optimization | Identified for a later validation against a representative generated TS input. |
| `sp_PBEPBE-GD3MBJ_QZ_singlet.jd` | Single-point energy calculation | Identified for a later validation against a representative generated single-point input. |

Jonas confirmed that the SHA-256 of the live generated input matched the reference after removing only the memory and processor directives from each of its five steps. This verifies byte-for-byte agreement for the manual `nosub` run, including the geometry, routes, custom basis, effective core potential and dispersion settings.

An ordinary minimum from the supplied project job file is one scheduler job with five Gaussian steps. The first HF single point takes the XYZ coordinates and inline basis and effective core potential. A DFT single point and wavefunction stability step precede the geometry optimization. A frequency step follows it. The last four steps read the geometry, basis and guess from the checkpoint produced earlier in the same input. A successful stability step alone does not establish that the geometry has converged.

The local pilot accepts this sequence and the original single-step optimization. Each linked step must name the same attempt-local checkpoint. The later steps must retain the charge and multiplicity and take their geometry and guess from that checkpoint. The app reviews and submits the complete file, including its basis data, dispersion parameters and all five routes. The local stand-in also offers `linked-minimum.jd` with synthetic water data to exercise this case.

Jonas's two-step example, 2026-11-25. Both invocations use the submission workspace as their working directory. The geometry and generated input share a filename stem.

| Operation | Example invocation | Result |
|---|---|---|
| Prepare | `submit_all_DFT.sh minimum.jd example.xyz nosub` | Creates `example.inp` for inspection or revision. No job is submitted. A bare job filename refers to a file in the workspace. The wrapper also accepts an absolute job-file path, so the helper can select the file from a trusted project directory. |
| Submit | `submit_job_g16-C.01 example.inp -n 1 -c 40 -t 24` | Submits the prepared input and creates `example.log` in the submission workspace. This workflow always requests one node. The example requests 40 CPU cores and 24 hours of wall time. |

Jonas confirmed with `command -v` on a Saga login node that the installed submission entry point is `$HOME/tools/uibkvant-tools/runnable/submit_job_g16-C.01`. This lookup identified the wrapper without invoking it.

#### First submission of an enrolled minimum

Preparation alone ends at `nosub`. For the local acceptance test, the fixture operator runs the helper's `enable-submit` command to enroll the fixed wrapper for that preparation. The helper pins the resolved executable and its SHA-256. This command is outside the agent interface. The pilot fixes the resource request at one node, 40 cores and 24 hours. On 2026-11-27 Jonas selected this allocation for the first live submission of the enrolled minimum. The user confirms the attempt in the app. Resource selection for later node jobs is set by the operator under "Adjustable job settings and login time" (D278).

1. Call `prepare_saga_minimum` in the investigation. With submission enabled, the response includes an attempt ID and the approved input revision. The app retains the complete input for review.
2. Request `submit_prepared_job` with the server and attempt ID. The app shows the input, SHA-256, account, host, submission directory and resources. Declining leaves the scheduler untouched. On confirmation, the keeper signs the fixed request for the enrolled attempt. The helper verifies the signature, checks the current input against the approved digest and claims the attempt before invoking the wrapper.
3. The wrapper runs from a fresh `prepare-<attempt>/submission/` directory containing only the verified input. This prevents the wrapper from automatically staging an unrelated matching checkpoint. A single unambiguous `Submitted batch job <id>` stdout line supplies the Slurm ID. An explicit Slurm submission failure is recorded as rejected. Missing or conflicting evidence leaves the attempt uncertain.
4. After a lost reply, use `get_prepared_job` for the same server and attempt. The cluster record survives a disconnect. An accepted submission returns the recorded ID and directory for `check_server_job`. A claimed attempt cannot invoke the wrapper again. If its outcome stays uncertain, the operator checks the scheduler and wrapper records before deciding how to proceed.

The local end-to-end test uses loopback SSH and a scheduler stand-in. Run `uv run pytest -q tests/test_remote.py -k enrolled_saga_minimum` to exercise app review, refusal, acceptance and recovery. The standalone helper and keeper checks are in `tests/test_saga_submission_helper.py` and `tests/test_saga_submission_transport.py`.

Jonas's read-only `namei -l` check on Saga found an operator-owned symlink from the configured command to `../source/job_submission/src/g16-C.01.sh`. The target has mode `0775`. Several directories below the operator's `2700` home have mode `2775`. Group members cannot traverse that home through this path. The helper accepts group write on the resolved installation below a canonical operator-owned home with no group or other permission bits. A group-writable executable must have a single hard link. The helper rechecks the resolved path, permissions and digest before submission. Private authorization records have separate permission checks.

To verify the live installation, copy the checkout's `src/chembook3d/remote/saga_prepare.py` to `~/saga_prepare.py` on Saga and run `python3 ~/saga_prepare.py check-wrapper` in the Saga terminal. This read-only operator command reports the resolved wrapper and SHA-256 using the existing preparation enrollment. Jonas reported `ok: true` on Saga. The command resolved to `$HOME/tools/uibkvant-tools/source/job_submission/src/g16-C.01.sh` with SHA-256 `70df8739fd08842d6c4115425fb00ac072569cc186553f05cb9c64beccb147f7`. This digest identifies the wrapper executable. The Gaussian input has its own digest.

For the live refusal test, the operator installs the checked helper using the existing-enrollment procedure above, then runs `python3 ~/.local/lib/chembook3d/saga_prepare.py enable-submit` in the Saga terminal. This persists the enrolled wrapper and resource request for the current minimum. On 2026-11-27 Jonas reported that Saga enabled submission for the same attempt ID returned by both earlier preparations. In the updated app, prepare the same minimum, request submission review, check the input digest and resources, and choose **Refuse**. Verify with `get_prepared_job` that the attempt is still `prepared` and has no job ID. A live acceptance test is a separate user decision.

The first live refusal test stopped at `prepare_saga_minimum` with HTTP 409 and the older keeper message “Install the matching Saga helper from this checkout.” The approval dialog never opened. That message covers both an unreadable installed helper and a different helper digest. The keeper loads its expected digest at startup. To diagnose the error, compare these read-only checks:

- On Saga, run `python3 -c 'from pathlib import Path; import hashlib; print(hashlib.sha256((Path.home()/".local/lib/chembook3d/saga_prepare.py").read_bytes().replace(b"\r\n", b"\n")).hexdigest())'`.
- From the workstation's pilot checkout, run `uv run python -c "from chembook3d.remote.saga_access import _sha; print(_sha)"`. This starts a fresh interpreter. If the digests match, refresh the existing keeper using the logout and restart procedure above. If the remote copy is missing or different, install the helper from the matching checkout. Both recovery paths preserve the existing enrollment and attempt.

On the next live check, the agent reported that submission was enabled and the attempt ID and input SHA-256 matched the enrolled minimum. Jonas clicked **Refuse** in the app. The subsequent status lookup returned `state: prepared` and `job_id: null`. The live refusal test passed.

On 2026-11-27 Jonas approved the same minimum in the app. The agent reported one submission call. A separate `get_prepared_job` lookup returned `submitted` with a numeric Slurm ID. Using the returned follow-up arguments, `check_server_job` found a matching wrapper start record at 07:53:07 CET. Its read of the developing Gaussian output was refused because the scratch directory is outside the enrolled pilot. No terminal wrapper record or Gaussian step results were available at that check. The operator subsequently chose a smaller molecule for the end-to-end copy-back test.

The workspace `.log` is the submission wrapper's job record. It reports the separate run directory and is updated as the job completes, times out or fails. The developing Gaussian `.out`, checkpoint and other calculation files are in the run directory. On normal completion the wrapper copies files back to the submission workspace. When Gaussian exits with a fatal error, the wrapper also copies back the `.out`, which contains the Gaussian diagnostic. After a crash or wall-time exit the wrapper updates the workspace `.log` and the calculation files survive in the run directory. Copy-back may or may not have occurred. Inspect the output for this attempt in the workspace if present, or in its verified run directory otherwise.

For agent follow-up, consult the wrapper log for job state and the Gaussian output for scientific progress or termination. The cluster helper must verify a reported run directory against the approved read scope and its association with this job before retrieving files (D266). Report unavailable output explicitly if that check fails or the files are gone.

An earlier completed run can exercise result reading while the live trial runs. The operator can copy its matching wrapper `.log` and Gaussian `.out` into a fresh directory beneath the pilot, preserving their original filenames and modification times. Use the Slurm ID from the archived log and the copied log path with `check_server_job`. Record the wrapper outcome, optimization convergence and frequency results against the archived ID. If only the Gaussian output is available, `summarize_server_file` exercises the chemistry parser alone. An end-to-end trial also needs follow-up against its own receipt and output.

The archived-run check passed on 2026-11-27. Jonas reported that the agent identified the older Slurm job from its wrapper log and that `check_server_job` attributed the sibling output to that job. It reported normal wrapper exit and normal Gaussian termination for all five steps, convergence in the fourth (optimization) step and no imaginary frequencies in the fifth (frequency) step. This verifies result reading from an already copied-back output. The original live run was retired as an acceptance test before its terminal result was observed.

The replacement molecule is [water-pilot.xyz](../../tests/fixtures/gaussian/water-pilot.xyz), a synthetic bent water geometry. The existing singlet minimum job description has basis rules for hydrogen and oxygen. Generate the reference in a fresh `min-test-water-…` directory with the same generator, job description and `nosub`. Check the generated input for neutral singlet water and four Link1 separators, then record its digest before enrolling the new reference. Jonas reported that the manual Saga generator exited with `nosub`, produced the expected O/H/H coordinates with charge and multiplicity `0 1`, and wrote four Link1 separators. The generated water input SHA-256 was `a798aefe57e5b67fd5c16622d056424549832e1631d1e3dc2dc95818d1b7fc90`. Setup selects a new active attempt. The live water acceptance test passed on 2026-11-27. Jonas reported that `get_prepared_job` returned Slurm job ID `21309563`. Using the receipt's follow-up arguments, `check_server_job` attributed `submission/water-pilot.out` in the same attempt to that job and reported normal wrapper exit. All five Gaussian steps terminated normally. The optimization converged in step 4, and step 5 reported three vibrational frequencies with zero imaginary modes. Follow-up required no resubmission.

### Your own input builder (D279)

_Proposed 2026-11-30 after Jonas: "We should have a command from hpc helper that lets us enroll the "build input file" command. This would allow users to use their own scripts (since we are not providing mine)." Jonas answered Q125–Q130 the same day with the recommended option on each (D279). The build waits for his go._

**Today.** Every node job (D271–D277) builds its Gaussian input with Jonas's generator, which the helper finds at the fixed path `~/tools/scripts/submit_all_DFT.sh` (`project_tools`). The helper runs it in a fresh attempt folder as `GENERATOR /…/jobdescriptions/NAME.jd GEOMETRY.xyz nosub`, with no input stream, its output streams discarded and a 90 s limit, then reads `GEOMETRY.inp` and checks it. `enroll-jobs` pins the generator's SHA-256 beside the job descriptions, and a changed generator is refused until the operator enrolls again. Chembook does not ship this generator, so another person can only use node jobs by putting a script of their own at that exact path.

**What else is still Jonas's.** Swapping the builder alone does not make node jobs usable for someone else. Three more pieces are specific to his setup:

| Piece | Where it is fixed | Effect on another person |
|---|---|---|
| The input's layout | `check_node_input`, `child_input` and `constrain_optimization` require his five linked steps (SP, SP, stability, optimization, frequency). The TS child is steps 4 and 5, and the freeze and the scans edit step 4. | A builder that writes one `Opt Freq` step, or an optimization followed by a frequency step, is refused. |
| The first enrollment | `enroll-jobs` builds on the D266 pilot's `setup`, which needs a hand-verified reference input made with a job description of the fixed name `min-go_PBEPBE-GD3MBJ_DZ_singlet_CONVER9.jd` (`JOB`). | Nobody else can get started. |
| Submission | The wrapper is fixed at `~/tools/uibkvant-tools/runnable/submit_job_g16-C.01`. The helper reads its `Submitted batch job` line, its `.log` record (start, end, cancellation, wall time) and the `.out` and `.fchk.gz` it copies back. | Works for people whose group has the same tools installed. Anyone else needs a submit command that behaves the same way. |

**Proposal.** The operator enrolls a builder in their own Saga shell, like `set-budget` and `set-resources` (D278c):

```
python3 ~/.local/lib/chembook3d/saga_prepare.py enroll-builder /path/to/make_input.sh
python3 ~/.local/lib/chembook3d/saga_prepare.py enroll-builder /path/to/make_input.sh --test ru.xyz 0 1
python3 ~/.local/lib/chembook3d/saga_prepare.py enroll-builder default
python3 ~/.local/lib/chembook3d/saga_prepare.py enroll-builder
```

The first line enrolls a script, the second checks it on the operator's own test geometry instead of the built-in water, the third goes back to `~/tools/scripts/submit_all_DFT.sh`, and the last prints what is enrolled. Without `enroll-builder` nothing changes, so Jonas's setup keeps working as it is.

| Part | Proposal | Boundary that stays |
|---|---|---|
| Who enrolls | Only the operator, on Saga. | No MCP tool, helper operation or app route enrolls or changes a builder. The app's Saga file access cannot reach the private control files. The agent sees the builder's name and digest in each preparation, and the review shows them. |
| What is pinned (Q129) | The script's resolved path and SHA-256 in `.submit-node.json`, after the trust checks the wrapper passes today: a regular executable file owned by the operator or root, not writable by others, outside the pilot, in a trusted chain of directories. | Checked again before every preparation. A changed script is refused with "enroll the builder again". A prepared attempt keeps the digest it was built with, and a retry (D272c) is refused across a re-enrolled builder, as across a re-enrolled job description. |
| How it is called (Q126) | As today, so Jonas's generator works unchanged: `BUILDER JOB_FILE GEOMETRY.xyz nosub` in a fresh attempt folder that holds only the XYZ, with no input stream and a 90 s limit. The helper adds fixed variables: `CHEMBOOK_KIND` (`minimum`, `ts` or `sp`), `CHEMBOOK_CHARGE`, `CHEMBOOK_MULTIPLICITY`, and `CHEMBOOK_NODES`, `CHEMBOOK_CORES` and `CHEMBOOK_HOURS` from the attempt's job settings (D278). The builder's own messages go to `builder.log` in the attempt folder (at most 64 KiB), so a failure can be read. | The agent controls none of the arguments: the job description is an enrolled name, the kind comes from the operation, charge and multiplicity are whole numbers from the node, and the job settings are the operator's. |
| The geometry it gets | The helper writes the XYZ itself from the parsed atoms: the atom count, the file's stem as the comment line, and one row per atom with 10 decimals, as it already does for a scan top and a single point. | Closes gap 5 of the safety review: the agent's comment line never reaches a builder. |
| What it must write (Q127) | `GEOMETRY.inp`, UTF-8, at most 256 kB, with exit status 0. Other files it leaves are ignored and never submitted. The input must fit one layout rule (Q127a): any single-point or stability steps, then exactly one optimization step, then at most one frequency step (or `Freq` on the optimization's route); the first step starts from the XYZ and every later step reads the attempt's checkpoint geometry and guess; every step has the node's charge and multiplicity. His five steps fit. The freeze and the scan constraints go on the one optimization step, and a single point still has no `Opt`, `Freq`, `IRC`, scan or dynamics (D272f). | All of today's checks stay: only `%chk`, `%mem` and `%nproc` directives, the attempt's own checkpoint, the XYZ's atoms and coordinates in the first step, no `@` includes. |
| The TS child | When the TS input's optimization step reads the checkpoint (his layout), the child is that step onward with the parent's checkpoint staged, as now (D271b). Otherwise the child is the whole TS input on the parent's last geometry, as the child from a scan top is (D277b). | The D269 floor and D272d verification are unchanged. |
| Checked at enrollment (Q128) | `enroll-builder` runs the script once for each enrolled job description in a temporary folder, on built-in neutral singlet water or the operator's `--test` geometry, applies the checks a preparation applies and refuses the enrollment with the reason when one fails. `enroll-jobs` repeats the check with the enrolled builder. Nothing is submitted. | The same checks run again at every preparation. |

**A standard builder (D279g).** Jonas, 2026-11-30 19:07Z: "Could we maybe provide an MVP standard wrapper?" His own script is a convenience wrapper around [AutoCompChem](https://github.com/denoptim-project/AutoCompChem) (AGPL-3.0; installed as its own README describes, and Chembook3D's guide only links to it), whose `PrepareInputGaussian` task does the real work: it reads a job-details file (the text `.jd` format or JSON), an XYZ geometry, `CHARGE` and `SPIN_MULTIPLICITY`, and writes the Gaussian input to `PATHNAMEOUTPUT` (checked in AutoCompChem's `ChemSoftInputWriter` and its tests t41, t42). Chembook3D can ship a minimal builder that follows the D279 call and does only that, for example:

```sh
#!/bin/sh
# Chembook3D standard input builder (D279): BUILDER JOB_FILE NAME.xyz nosub
set -eu
AUTOCOMPCHEM="autocompchem"   # the operator sets this once, then runs enroll-builder
"$AUTOCOMPCHEM" -t PrepareInputGaussian --jobDetailsFile "$1" --inputGeometriesFile "$2" \
  --charge "$CHEMBOOK_CHARGE" --spin_multiplicity "$CHEMBOOK_MULTIPLICITY" \
  --pathnameOutput "${2%.xyz}.inp"
```

The operator copies it outside the pilot, sets the one line that says how to start AutoCompChem (the helper's login has no conda environment active), and enrolls it like any builder, so the D279 test at enrollment shows at once whether it works with their job descriptions. The layout of the input comes from the job description, so it still has to fit the rule of Q127. Tests run it against a stand-in `autocompchem` that checks the arguments it gets; AutoCompChem itself is not installed in CI.

**Scope (Q125).** Recommended: the builder, the layout rule and a start without the D266 reference: a new operator command `init PILOT_FOLDER` enrolls the pilot for node jobs alone, with no hand-made reference input, while the older D266 operations (enrolled minimum, archived TS bundle) keep needing `setup`. The UiBKvant wrapper stays the only submit command for now, so this serves people whose group has those tools on Saga. An enrolled submit command, with its own contract for the receipt line, the log record and the files it copies back, is a larger job and would be scoped on its own.

**Build.** Two PRs after D278's `set-resources` (#326), since the builder reads its job settings. (1) `enroll-builder`, the pin, the call with its variables, the helper-written XYZ, `builder.log` and the enrollment check. (2) The layout rule, the TS child for other layouts, and `init`. The helper needs one reinstall after each. Until an operator runs `enroll-builder`, Saga jobs behave exactly as now.

**Tests.** The loopback stand-in and the Linux helper tests: a builder refused for each failed trust check, a changed builder refused before preparation, a retry refused across a re-enrolled builder, the variables a builder receives, an agent XYZ with a hostile comment line reaching the builder as the stem, a single-step `Opt Freq` builder and a two-step builder prepared, frozen, scanned and given a TS child, an enrollment refused when the test input breaks the rule, and `init` without a reference.

**As built, part 1 (FR-SSH-34, A206).** The helper's SHA-256 changes, so update the workstation checkout, transfer its `src/chembook3d/remote/saga_prepare.py` and reinstall it with the same `install -m 600` command, then log out of Saga, close the app and start it again (the keeper's protocol is 13). Nothing else is needed: without `enroll-builder` the helper keeps using `~/tools/scripts/submit_all_DFT.sh` with the same checks as before. What changes for every node job is that the helper writes the XYZ itself (the stem as the comment line, 10 decimals), passes the `CHEMBOOK_*` variables, keeps the builder's messages in `builder.log` and stops it, with everything it started, after 90 s. `enroll-jobs` now tests the builder on each job description (built-in water as a neutral singlet; add `--test FILE.xyz CHARGE MULTIPLICITY` for job descriptions written for another state or that need other elements). To use another builder, for example the standard one, transfer `src/chembook3d/remote/saga_build_input.sh` from the workstation checkout as for the helper, into a folder outside the pilot such as `~/tools/scripts/`, set its `AUTOCOMPCHEM` line to how AutoCompChem starts on Saga, and run:

```
chmod 700 ~/tools/scripts/saga_build_input.sh
python3 ~/.local/lib/chembook3d/saga_prepare.py enroll-builder ~/tools/scripts/saga_build_input.sh
python3 ~/.local/lib/chembook3d/saga_prepare.py enroll-builder
```

The second command prints the enrolled builder, its digest and the job descriptions it passed. A builder enrolled before any job description waits for `enroll-jobs`, which tests it. The review of every node job ends with `Input builder NAME SHA-256 DIGEST`. Part 2 (the layout rule, the TS child for other layouts and `init`) follows; until then an enrolled builder must write the five steps.

**As built, part 2 (FR-SSH-35, A207).** The helper and the keeper check every node input by the layout rule of Q127 instead of the five steps, and a minimum or TS input must also compute frequencies after its optimization (a separate step or `Freq` on its route), since the parent's modes and the checks of D272d need them; a relaxed scan drops that frequency. The freeze and scan constraints follow the molecule of the optimization step, before a basis set or effective core potential section when that step starts from coordinates. `Opt Freq` on one route prints two job steps (Gaussian's internal second step), and the readers of outputs count it so. When the TS input's optimization starts from coordinates, the TS child is the whole input, built a second time in the child's folder on the last geometry of the parent's checkpoint, with nothing staged; the workstation's archived-bundle check of the child runs only for Jonas's layout. A pilot without the hand-verified reference input is started with `init`, from the transferred helper:

```
python3 saga_prepare.py init /cluster/projects/nnXXXXk/USER/chembook3d-pilot
python3 ~/.local/lib/chembook3d/saga_prepare.py enroll-jobs MINIMUM.jd TS.jd [SP.jd]
```

`init` installs the helper and the `geometries` folder as `setup` does and refuses when the account already has a pilot enrolled; the enrolled minimum, its submission and the archived TS replay refuse on such a pilot. The helper's SHA-256 changes again and the keeper's protocol is 14: reinstall `saga_prepare.py`, log out of Saga, close the app and start it again.

### Your work folder (D281)

The work folder of node jobs can have any name of letters, digits, `-` and `_` (FR-SSH-36, A208); it still sits directly in the operator's project folder, beside `jobdescriptions`. `init` takes only a new, empty folder. To move node jobs to a new folder, the operator imports every finished node job first, then runs, in their own Saga shell:

```
mkdir /cluster/projects/nnXXXXk/USER/NEW_FOLDER
python3 ~/.local/lib/chembook3d/saga_prepare.py init /cluster/projects/nnXXXXk/USER/NEW_FOLDER --switch
python3 ~/.local/lib/chembook3d/saga_prepare.py enroll-jobs MINIMUM.jd TS.jd [SP.jd]
python3 ~/.local/lib/chembook3d/saga_prepare.py set-budget 4 4000
```

The switch is refused while a node job of the current folder is queued or running. The old folder and its results stay as they are, and its enrollment files are kept in `~/.local/lib/chembook3d/retired-<attempt>/`. The input builder and the job settings stay enrolled. The helper's SHA-256 changes with D281: reinstall `saga_prepare.py`, log out of Saga, close the app and start it again, both after installing and after a switch.

### Exceptions the person approves (D303)

_Proposed 2026-12-03 from a request the in-app agent wrote and Jonas passed on. In one case a relaxed scan (D277) had visibly passed its energy maximum while still running. The person wanted to stop it and send the top straight to TS optimization, and Claude had no tool for that. The agent asked for four exceptions to the Saga node-job order, each approved by the person. The import problems in the same request are scoped separately. Jonas answered Q131–Q136 the same day (D303): the recommended option on Q131, Q132, Q135 and Q136; on Q133 the approval offers both, keeping the scan running or stopping it, and on Q134 today's behaviour stays._

Today's order is a good default and stays the default. A TS child needs a finished constrained parent (D271b, D302) or a finished scan (D277b). The scan top reads the scan's own copied-back output. Reads stay inside the work folder (D266, FR-SSH-24). A cancellation stops the node and is never retried (D272c, "What stays as it is" above). Each exception below relaxes exactly one of these rules for one job, after the person approves it in the app.

**What the code does today.** Checked on main at 0e0644e.
- The helper's `scan_output` needs only a Slurm receipt and `submission/<stem>.out`, not a finished job. A timed-out scan whose output was copied back already gives a top today. A running scan (output only in the run directory) and a cancelled scan do not: the wrapper skips copy-back on a manual cancel (see "Evidence from Saga startup and completion logs").
- Scan top and scan continuation accept any file at `submission/<stem>.out` without checking that it belongs to the job. Import (D271e) checks the copy-back record and the time window. The agent cannot write there (only flat `.xyz` files in `geometries/`), so this is an attribution gap, not a forgery path. Jonas chose to keep this (Q134 c).
- The helper already writes a full TS job from coordinates for a scan top (D277b), with no constrained parent and no D269 mode gate before it. The verdict (D272d) checks the result afterwards.
- `node_status` returns only the stored receipt, and the watcher (D272g) reads only the wrapper log, so nothing reads the Gaussian progress of a running job. The run directory is named in the wrapper log (`Work space:`) and lies outside the work folder, so every read there is refused.
- Stop is page-only and signed. The helper writes a stop marker and runs `scancel`, and copies nothing back.

| Exception | Proposal | Boundary that stays |
|---|---|---|
| TS from a chosen structure (Q132) | New helper operation that prepares the enrolled TS job, all steps, from an XYZ in `geometries/` that the agent writes from a node's geometry, an imported structure or a chosen frame of an output. The agent gives the seed (D271f) and names one to four bonds that should change in the TS. The helper records them as the job's frozen coordinates, so the verdict (D272d, D269 floor, D302) checks the imaginary mode against them. Charge and multiplicity are checked as for a parent. | One of the request's 2 TS children (D271c). The budget applies. The same verdict. The review shows the structure, its source and the named bonds. |
| Scan top from an unfinished scan (Q133, Q134) | For a running scan the helper copies its `.out` into a new snapshot file in the attempt's folder (size, SHA-256, time, Slurm state) and the scan keeps running, or the person stops it and the top comes from its salvage snapshot (below); the approval offers both each time (Q133 c). The scan-top step reads the snapshot with the same shape rules (D277b): only converged points count, and the top needs a lower converged point on both sides. A file copied by hand into the submission folder is read as today (Q134 c). | The helper, not Claude, reads the output. When the scan keeps running, both the scan and the TS child are charged. Claude still cannot write an output file. |
| Reading a running job's output (Q135) | New read-only helper operation that returns a byte range of the `.out` of one of the agent's own node jobs while it runs, with the job's Slurm state. The helper finds the path itself from that attempt's wrapper log (job ID and name must match) and requires it under the scratch root the operator enrolled. Regular files only, no symbolic links, no listing, nothing else in the folder, at most 1 MiB per read. The app parses it as a Gaussian output, so the agent and the watcher see the converged points and energies so far. | Reads only. The agent's own jobs only. No shell. |
| Stop and salvage (Q136) | The agent may ask to stop one of its running node jobs to use what it has done. On approval the helper copies the job's `.out` from the run directory into a new file in the attempt's folder, with a record of its size, SHA-256, time and the job's Slurm state, then cancels the job, then copies again if the file grew. The ending is recorded as "stopped to salvage" with the reason. It is a class of its own: never retried (as a cancellation), but it does not stop the node. Scan top, scan continuation and a TS from a chosen structure may follow from it. | Signed stop as today. A plain Stop by the person still stops the node. The budget charges the time used. |

**Approval (Q131).** Each exception is a confirmation in the app that shows which rule it sets aside, the agent's reason, and what the job will do. "Work on its own" never approves it: it is an action with no automatic approval, and the routes check that the person confirmed it, so calling them directly does nothing. Jonas chose (Q131 a): the approval covers preparing that one job. Its submission then follows the usual rule (D272b), so with the Saga tick box on it goes within the budget without a second click. Reading a running output (Q135) is not approved per read; the operator grants it once by enrollment.

**Record.** The attempt's record and the helper's receipt on Saga hold the exception (`rule`, `reason`, the confirmation, the time). The review shows it first. The calculation notes of whatever is imported from the job start with it, as a retry's note does today. The node's history gets an entry when the person approves it.

**What stays as it is.** The job descriptions, builder and job settings stay the operator's (D278, D279). Per-request counts (D271c, D277) and the standing budget (D272a) apply to every exception job. Verification is unchanged (D272d). Claude still never edits or deletes a file on Saga; the snapshot is a new file the helper writes. No exception lets the agent choose a method, a resource or a file the helper reads as output.

**To confirm on Saga during the build.** Which scratch root the wrapper uses for the run directory (the evidence from the startup logs below suggests a per-user work area that survives a cancel). `enroll-scratch` checks that the operator's account can read it (A216).

**Build order (D303g).** (1) Approval and record, scratch-root enrollment, reading a running output and the snapshot, and scan top from a running scan: this covers the case that started the request. (2) Stop and salvage. (3) TS from a chosen structure. Built in #359, #360 and #361 (2026-12-04).

### Standing approvals for exceptions (D306)

On the night of 3–4 December the in-app agent worked alone on Jonas's Ru metathesis playground. From 07:08Z it waited for him: a relaxed scan had run past its top and then hit its time limit, and every way on (scan top from an unfinished scan, stop and salvage, a TS from a chosen structure) is an exception he approves in the app each time (D303a). Jonas was away, so the node stood still for hours. Jonas said on 2026-12-04 to fix this. A timed-out job's output now comes back by itself (A220), so a scan that timed out past its top continues without any exception. The remaining case is a scan that is still running and has clearly passed its top, and any other exception that comes up while he is away.

The design: the person may set a standing rule in advance that approves one kind of exception under stated conditions, for a stated time and number of uses. Claude can never set, widen or renew a rule itself, as D303 already says for single approvals. A use of a rule is recorded as an approved exception is (D303f), naming the rule in place of the person's confirmation. Everything else stays as it is: the per-request counts (D271c, D277), the standing budget on Saga (D272a), the enrolled job descriptions and job settings, the verdicts (D272d), and the rule that Claude never edits or deletes a file on Saga. The choices, answered as D306:

- Which exceptions a rule may cover (Q137).
- Where a rule is set (Q138).
- What a rule does with a running scan that has passed its top (Q139).
- How far a rule reaches (Q140).
- When a rule ends (Q141).
- What the person sees of each use (Q142).

Jonas answered all six on 2026-12-04 with the recommended option (D306). A rule covers only a running scan past a clear top, a highest converged point followed by two converged points that each fall. Under it Claude takes the top and prepares the TS child. The rule says whether the scan is stopped and salvaged (the default) or kept running with a snapshot. Rules are set in the app only, per investigation or playground. Each rule lasts for a time (default 24 hours, at most 7 days) or a number of uses (default 2), whichever comes first. Every use is recorded as an approved exception, naming the rule, and nothing waits for the person.

### Keeping the live Saga login out of the agent's reach (D312)

_Proposed 2026-12-11 after Jonas asked: "But in reality as long as you have claude running on your machine at the same time as a keeper access is running, it is theoretically a possibility for the agent to get access?" and "What is the closest we can come to zero without making it more difficult for the user to use the feature?" Checked against main at 2ec1f2d. Jonas answered Q148–Q151 the same day with the recommended option on each (D312); A226 holds Claude's build details._

**What a login gives.** While Jonas is logged in to Saga in the HPC tab, the keeper (D122) holds the 2FA connection and his shell. Whoever can talk to it gets his Saga account: `attach` types into the shell, and the file operations write in his home folder. Three things on this computer can talk to it: the keeper's port with the token in `remote/keeper.json` (config folder, readable by his Windows user only), the app's own routes on 127.0.0.1 (the terminal ticket and the login need the page's `Origin`, which only says that the request names a loopback page, `api/claude.py` `_refusal`), and the app's page in a browser. The keeper has no command operation of its own (D122d).

**The in-app agent.** The panel's Claude cannot reach any of the three today, by more than one measure:

- It has no shell and no file reading: `claude --tools` offers only WebSearch, WebFetch, ToolSearch and Skill (D276), the settings deny Bash, PowerShell, Monitor, Read, Glob, Grep, Edit, Write, Task, Agent and others again, and an older Claude Code without `--tools` refuses to start.
- Its MCP server is Chembook's own: `--strict-mcp-config` loads no other, and it calls fixed app routes, marked as the agent (`x-chembook-client: claude`) and without an `Origin`, so every page-only route refuses it, including Stop and the terminal.
- Chembook's own file tools do not show `keeper.json`. Checked on 2026-12-11 with a copy of it: `summarize_file`, `get_file_structure` and `import_file` refuse it as "not a Gaussian, ORCA or xTB output file" without any of its text, `survey_folder` counts it among other files, `read_pdf` reads PDFs only, and `list_folder` gives names and sizes, never contents (D225).
- WebFetch cannot open the app's routes: Claude Code turns http into https and refuses localhost, and the app serves plain http. The keeper speaks one JSON line over TCP, not HTTP.
- It has no browser (D285, `--no-chrome`, `mcp__claude-in-chrome` denied).

What is left for the agent: Claude Code failing to apply its tool list and its deny rules at once, or a setting outside Chembook's control loosening them (Jonas's own `~/.claude/settings.json` and plugins load in the panel today). Within its tools, prompt injection can still lead it to misuse what it is allowed: submissions within the standing budget (D272b), new files in the pilot directory when the HPC tick box allows it (D126, D301). Those are bounded on Saga and are not this proposal's subject.

**Other programs running as Jonas.** Any program that can run code as his Windows user can reach the login while it is live: Claude Code with a shell in a terminal, a Remote Control session, an agent that drives a browser to the app's page, or malware. Not only through `keeper.json`: it can send the app's routes the same `Origin` the page sends, type into the page, or read the app's memory. Windows does not keep programs of one user apart, so no measure inside Chembook takes this to zero. What helps is outside Chembook: log out of Saga in the HPC tab (or let the idle logout do it) before another agent with a shell or a browser works on this computer, or run such agents in WSL2 with Claude Code's sandbox on, which runs commands in a network namespace with no route to Windows' 127.0.0.1 unless it is allowed.

**Measures considered.**

| Measure | Verdict | Why |
|---|---|---|
| Split the keeper token: the shell key only in memory, handed to the app; the file token only for helper operations (offered 2026-12-11) | Not recommended (Q151) | The login is meant to outlive the app (D122): the app stops when its last tab closes (D107) and restarts after every update. A new app process would not have the in-memory key, so the terminal would need the password and one-time code again after each restart. It would also not stop a program with a shell, which can use the app's routes instead. The only readers it stops are those that read files but cannot open a connection, and those cannot use the token anyway. |
| Claude Code's sandbox for the panel (offered 2026-12-11) | Not useful here | It does not run on native Windows ("On native Windows, Claude Code runs commands unsandboxed"), and it covers shell commands only: "Claude's file tools, MCP servers, and command hooks run outside it" (code.claude.com/docs/en/sandboxing, read 2026-12-11). The panel has no shell, so it would add nothing. |
| Panel in Claude Code's restricted mode (Q148) | Recommended | `claude --restricted` (Claude Code 2.1.248 or later) loads only managed settings and the `--settings` file Chembook writes, refuses `bypassPermissions`, and keeps a tool it removes only when `--tools` names it, which Chembook already does for WebFetch. Jonas's own hooks, plugins, permission rules and default mode stop applying in the panel. The app copies only his `model` setting into the panel's settings, so the panel keeps the model he chose. An older Claude Code refuses the unknown option and the panel says to update it, as with `--tools` (D276). The build checks that the panel's slash commands, help skills and Stop hook still load; if they do not, `--setting-sources` with no user source is the fallback. |
| Chembook's file tools refuse the config folder (Q148) | Recommended | A third measure behind the tool list and the deny rules: `list_folder`, `summarize_file`, `get_file_structure`, `survey_folder`, `import_file` and `import_folder` refuse any path inside the app's config folder (the keeper's files, `servers.json`, `known_hosts`, the panel's own working folders, the logs). No output they read lives there: local and cloud jobs keep theirs in the investigation folder, and files copied from Saga go to temporary folders. `read_pdf` is left as it is, since it opens PDFs only and a PDF Claude's web fetch saved may lie in the panel's working folder. |
| Page-only routes accept only the app's own address (Q148) | Recommended | Today any loopback `Origin` on any port counts as the page (gap 8 of the 2026-11-29 review). Pinning it to the app's own host and port stops another local web page in the same browser, such as a development server, from using them. It does not stop a program that writes the header itself. |
| Only the person's actions keep the login alive (Q149) | Recommended | Today every successful keeper operation resets the idle time (A69, D278e), so an agent working alone keeps the login alive for as long as it works; only the watcher's status reads are left out (D272g). The app would mark every request from the agent (`x-chembook-client: claude`) as quiet, as the watcher's are (`client.QUIET`), so only what the person does on the app's page counts: typing in the terminal, copying files, inspecting, preparing or confirming jobs. The login then ends at the idle time after the person's last action. Jobs on Saga keep running; the watcher imports their results after the next login. |
| Pause on Saga and Stop all (Q150) | Recommended | Today the only brake is Stop on each job; the budget's minimum is one job (D272b). The helper would refuse every node submission while a pause file exists in its control folder, checked inside the submission lock. The operator sets it with `saga_prepare.py pause`; the app's Saga section gets Pause and Stop all (pause, then the person's signed Stop of every node job this computer submitted that is still submitted, queued or running, in any investigation). Both are page-only and not MCP tools. The agent's submission is refused with "Saga jobs are paused" and the guide tells it to stop and report. Resume per Q150. Needs a helper reinstall on Saga, and one new login after the update (the keeper restarts on a new protocol). |

**What would remain after Q148–Q150.** For the agent: Claude Code ignoring its tool list, its deny rules and restricted mode at the same time, with Chembook's file tools still refusing the config folder; and if that ever happened, nothing in Windows itself would stop it. The login would also end at the idle time after Jonas's last action instead of lasting while the agent works, and Pause and Stop all are one click away. For other programs running as Jonas: unchanged, as above. These are measures in place, not a guarantee.

**Extra steps for the person.** None in normal use. After the build: one helper reinstall on Saga (Q150) and one new Saga login after the update. A run left to the agent for longer than the idle setting (1–72 h, default 24) since Jonas last acted ends its login; he raises the setting for such runs.

### Continuing Saga work on another computer (D320)

_Proposed 2026-12-18 after Jonas asked: "is there a shared log for the agents so that something I started on one machine can be continued with ease by an agent on another machine? For example, if I have instructions to complete a node using HPC cluster, and there are some running jobs there, will another agent be able to know what to check later on?" Checked against main at 8f96bc7. Jonas answered Q169–Q174 on 2026-12-18 with the recommended option (D320)._

**What happens today.** Git sync (D71) carries the investigation folder: the database with its nodes, imported calculations, notes and history, and the copied output files. Everything about Saga node jobs stays in the app's config folder (`remote/`) on the computer that prepared them:

| Store | What it holds | Tied to that computer by |
|---|---|---|
| `prepared-jobs/<attempt>.json` | The reviewed job: node, kind, input, geometry, frozen coordinates, Saga folder, seed, parent or retry | `folder` (local path), `server_id` |
| `saga-watch/<attempt>.json` | Slurm job ID, state, last look, ending, verdict, import result | `folder`, `server_id` |
| `saga-node-requests/<request>.json` | The person's request for a node (D271c); its start count is counted from this computer's prepared jobs | `folder`, `server_id` |
| `saga-node-salvage/<attempt>.json` | An approved stop and salvage (D303) | |
| `saga-node-imports/<attempt>.json` | That the result was imported into this computer's database | |
| `standing-rules/<investigation>.json` | Standing approvals (D306), per computer on purpose | `folder` |

The signing key (`key_id`), the job descriptions, the builder, the budget (D272a), the pause (D312) and the work folder (D281) are kept by the helper on Saga, so they are the same for every computer that logs in as the same Saga user. For each attempt the helper keeps its claim and receipt files and `node-<attempt>/submission/`, but not which investigation or node the attempt belongs to. "Work on its own" (D272) lives in the running app. The panel's conversation is kept by Claude Code in a working folder named from the investigation's full path. Neither reaches another computer.

So on a second computer, a node with jobs running looks like a node with nothing running. `list_saga_node_attempts` reads only that computer's records, its watcher follows only them, and nothing tells its agent what the first agent meant to do next. It could prepare and submit the same job again, within the budget and request counts. A second gap: while the first computer keeps the investigation open, the second pulls the last pushed copy, which can be hours old. If both then work, sync makes the person keep one database (D71), and the attempts recorded only in the other copy drop out of view.

**Proposal.**

1. *Records in the investigation folder (Q169).* Each attempt becomes one file, `saga/<attempt>.json`, holding what the prepared, watch, request and salvage records hold today, minus the local path and the local server entry. The Saga host and user stay in it, so another computer finds its own server entry for them, or says "Log in to Saga as USER to follow these jobs". Git sync carries the folder like any other file. The import marker goes: whether an attempt is imported is read from the database, which already records the attempt on the calculations it imported, so it always matches the copy in use. Each computer's own last look and paused state stay in its config folder. When the person keeps one database at a sync conflict, the other copy's attempt files are added back (attempt IDs are unique), and the watcher imports again any ended job the kept database lacks. On the first open after the build, the computer's records for that investigation move into the folder, finished at open the way D311's carry-over is. A playground merge (D311) becomes a move of files.

2. *A handover note per node (Q170).* `handover/<node>.md` in the investigation folder, in two parts. The app writes the facts whenever an attempt changes: the jobs with Slurm ID, kind and state, when they were submitted and last looked at, from which computer, and when the watcher looks next. The agent writes the rest with a new MCP tool, `write_node_handover`: the goal it was given, what it tried, what it is waiting for and what to do next (for example, "when the TS child ends, check its mode; if it slipped to the π-complex, run the scan from attempt …"). The guide tells the agent to read the notes of nodes with open work when it starts and when Work on its own is switched on, and to update the note before it waits or stops. The person sees the note in the node's Saga section. It is a summary, not the conversation.

3. *One computer at a time (Q171).* For each investigation one computer holds the Saga lease. The helper keeps it in its control folder on Saga: the computer's name, an ID made once per computer, the investigation ID and the time. Only the holder may follow, import, prepare, submit, retry or stop that investigation's node jobs; the helper refuses these operations from any other computer inside the lock it already takes for submissions. The watcher renews the lease at every look, and it lapses after 2 hours without a renewal (app closed, computer asleep, login ended). Another computer that opens the investigation shows "Saga jobs followed by PC-A, last look 10:42". **Take over** is the person's button. It is offered at once when the lease has lapsed, and otherwise with a warning that PC-A is still working. **Hand over** on PC-A stops its watcher for the investigation, brings the notes up to date, syncs and releases the lease. The agent can neither take nor release a lease. The lease guards against mistakes between Jonas's own computers; it is not a security boundary.

4. *What Saga knows (Q172).* The helper's receipt for each attempt also stores the investigation ID and the node ID (two opaque IDs, no names). After a take-over the app asks the helper for this investigation's attempts that are unfinished or not imported. Any that the folder lacks, because PC-A submitted them after its last push, are rebuilt from the receipt and the reviewed input kept beside it, and are marked "recovered from Saga". So a missed sync never leads to a job being submitted twice.

Two smaller questions: whether a linked investigation pushes on its own after Saga changes (Q173), and what happens to Saga work in a playground, which never syncs (D235, Q174).

**What stays as it is.** Standing rules (D306) and Work on its own stay per computer; the person sets them again on the second computer. The panel's conversation stays where it is; the note takes its place. Local jobs (D318) run on the computer that started them and are not handed over; the note names them. Each computer keeps its own keeper and Saga login, and the idle time (D312) is per computer. An exception (D303) is approved on the computer that asks for it.

**Extra steps for the person.** One helper reinstall on Saga for the lease and the receipts (Q171, Q172), as after D312. For each handover, nothing beyond Hand over on the first computer or Take over on the second.

**Build order if answered as recommended.** (1) Records in the folder, imports read from the database, conflict union, move at open. (2) Lease and receipt IDs in the helper (reinstall), Take over and Hand over, recovery from Saga. (3) Handover note, `write_node_handover`, the guide, and the push after Saga changes.

### Behaviour of the supplied preparation and submission scripts

`submit_all_DFT.sh` explicitly handles XYZ and SDF and invokes the configured Java generator's `PrepareInputGaussian` task, writing its output messages to `<stem>.accLog`. With one selected geometry, the `nosub` branch exits successfully without checking the generator's status or validating the new input. For agent preparation, supply one geometry and one trusted project job file in a fresh attempt directory. Verify that this invocation produced a usable input before offering it for review or submission.

`make_gaussian-linda_jobscript_for_SLURM.sh` uses the UiBKvant argument parser, calls `make_jobscript_for_SLURM` to generate the batch script, then calls `sbatch` outside debug mode. Its final `exit 0` does not preserve a failed scheduler exit status. Use the receipt to establish acceptance. A definite scheduler rejection and a lost reply require different follow-up. Jonas confirmed that `submit_job_g16-C.01` calls this script through a lightweight wrapper. The shared functions select files and generate the batch script.

In the supplied `functions.sh`, `parseCLIArgs` starts the input list with the positional file and adds explicitly listed files. Optional inclusion regexes can select further entries at the top level of the submission directory. The shared functions do not add all files with the input's basename by default. For agent submissions, resolve the approved input and checkpoint in the cluster helper and keep file-selection rules under site control.

The generated job constructs the run directory from the configured scratch root, login name, Slurm job ID and job name. For a fresh directory it copies the selected files, decompresses staged gzip files and runs the application preflight. An existing directory for the same ID and job name sets the wrapper's restart flag. It reuses that directory and skips staging and decompression. A new job ID starts a separate attempt even when its Gaussian input reads a previous checkpoint.

On reaching postprocessing, the job applies its output rules and normally removes the run directory after copying. A copy message is printed before the copy succeeds. In the default Gaussian regex path, the copy loop runs in a pipeline. With default Bash behaviour, the loop's `cleanup=false` on error does not reach the parent performing cleanup. Follow-up should verify each needed artifact at the destination and check the verified run directory if a copy is missing. Report an unavailable artifact if neither location holds it.

The preparation script discovers a tool installation and sources its site configuration. The submission script loads shared shell functions and embeds checkpoint names from the Gaussian input in its generated job. The restricted cluster helper must bind these dependencies to trusted installations, validate filenames and checkpoint references, and supply only the configured resource arguments. Agent write access must exclude control files and executable dependencies.

### Evidence from Saga startup and completion logs using Gaussian 16 C.01

On every job the wrapper searches the submission workspace for a checkpoint matching by name. On fresh staging, if it finds a match, it copies the checkpoint into the calculation workspace even when the submitted input never reads it. Determine whether a calculation depends on that checkpoint from the submitted input revision. A fresh calculation can create its own checkpoint. A restart or follow-on calculation that reads an earlier checkpoint requires the file under the expected name and in the required form before Gaussian starts. The Linda script also reads case-insensitive %CHK lines and rejects conflicting names in one input. For each distinct value it tries appending `.chk.gz`, `.chk`, `.fchk.gz`, then `.fchk`, taking the first existing candidate in that lookup. Explicit file lists or configured transfer rules may also select a checkpoint. Its preflight uses `unfchk` on formatted checkpoints after decompression when the wrapper's restart flag is off. The flag describes a wrapper path and should not be inferred solely from whether a chemistry input reads a checkpoint.

The submission wrapper prints job-name and checkpoint-search messages, then the Slurm receipt `Submitted batch job <id>`. Record that numeric ID with the cluster and attempt as soon as the receipt arrives. It confirms acceptance. The current queue state requires a separate status check. When the workspace log becomes available, use only records matching that job ID, since successive attempts can reuse an input name. If the connection drops before the receipt is captured, keep the submission outcome uncertain and reconcile before any retry.

| Evidence in the workspace log | Interpretation for follow-up |
|---|---|
| `Starting job <id>`, `JobName:` and `Work space:` | The start record identifies the running job and its calculation directory. Slurm's later `WorkDir=` identifies the submission directory. This example starts after the job leaves the queue. |
| `Running Gaussian` and a launch line naming the input and output, with no later entries yet | Report that the matching job started and the wrapper reached Gaussian launch. Look for the named `.out` in the verified run directory for progress. A missing or empty output at launch leaves progress unknown. The launch line is descriptive log text. |
| Gaussian module load and an input update before launch | The wrapper reports setting processor count and memory in the run copy of the input. Preserve the approved submission revision when comparing it with the input copied back. |
| `Checking normal termination` followed by the output filename and `normally terminated` | The wrapper found normal Gaussian termination. Inspect the corresponding output for optimization convergence and any requested frequency or mode checks. |
| Checkpoint formatting and individual copy-back messages | In this run the wrapper reported copying the input, output, compressed formatted checkpoint and `.fort.7`. It reported removing the binary checkpoint after formatting. Use the artifacts actually available when assessing a possible restart. |
| Slurm snapshot `JobState=RUNNING`, followed by accounting text `Job exited normally.` and `Job <id> completed at ...` | The snapshot was taken before the final accounting summary. Match the attempt ID and use the later terminal evidence. Earlier module, striping and missing optional-file messages also occur in this successful example. |
| `JOB <id> ... CANCELLED AT ...` followed by `Job was cancelled.` | Record the matching attempt as cancelled. In the observed manual cancellation, copy-back was skipped. The top-level task row shows exit status 0, the batch row shows signal 15, and the final accounting line still says `completed at`. That timestamp records the end of accounting for the job. The explicit cancellation supplies the outcome. Signal 15 alone does not establish who stopped the job or why. |

After a user cancellation, stop automatic retries and await a new instruction before another submission. If the user wants to inspect partial progress, look in the verified run directory for this attempt and report which files are available. The log alone does not establish how far the chemistry progressed.
