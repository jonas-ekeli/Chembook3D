# Chembook3D user guide

How to use Chembook3D once it runs. Installing and starting the app are in the
[README](../README.md#install-the-tools); what the app computes, and by which rules, is in the
README's [How energies are computed](../README.md#how-energies-are-computed).

- [Find your way around](#find-your-way-around)
- [Build the mechanism](#build-the-mechanism)
- [Energy profiles and the table](#energy-profiles-and-the-table)
- [Analyses](#analyses)
- [Structures in 3D](#structures-in-3d)
- [Calculations on this computer](#calculations-on-this-computer)
- [Sync investigations between computers](#sync-investigations-between-computers)
- [Share a read-only copy](#share-a-read-only-copy)
- [Settings](#settings)
- [Saga and other SSH servers](#saga-and-other-ssh-servers)
- [Claude in the app](#claude-in-the-app)
  - [Calculations in the cloud](#calculations-in-the-cloud)
  - [Claude Code in your own terminal, or Claude Desktop](#claude-code-in-your-own-terminal-or-claude-desktop)
- [When something goes wrong](#when-something-goes-wrong)

## Find your way around

The start screen creates or opens an investigation folder, and lists the ones opened recently.
A folder that was moved or deleted shows **Not found**; the **×** at the end of any row takes it off
the list (the folder and its files are not touched). Inside an investigation:

- the **outline** on the left lists reaction steps, branches, groups and nodes, with **Add node**
  and **Import…** at its top;
- the **canvas** in the middle holds the node cards and the transitions between them; the tabs
  above it switch to **Analyses** and **History**;
- the **inspector** on the right shows what is selected: a node's structure, calculations and
  energies, or a group, branch or transition;
- the **top bar** holds the investigation menu (click the investigation's name: sync, basis sets,
  read-only copy, **Shut down Chembook3D**), Settings, Local jobs, and the optional HPC and Claude
  panels.

Most actions are also in a right-click menu on a card, an arrow or the empty canvas, and every
command can be found by name in the command palette (Ctrl+K, ⌘K on a Mac). Press **?** for the
keyboard shortcuts. Settings marks which settings belong to this computer and which to the open
investigation.

## Build the mechanism

**Nodes.** **Add node** makes an empty node; **Import…** reads an output file into a new node, or
a CREST ensemble into a group. You can also drop files on the canvas, or on a selected node's
inspector to add calculations to it. The preview shows which node each job goes to and its level
of theory before anything is written; see the README for how a file is
[matched to a node](../README.md#from-output-file-to-energy). A whole folder is imported with
**Import this folder…** in the import dialog's file browser.

A node made with **Import…** is put at a free spot, and the canvas moves to it. To add the file to
a node you already have, choose it under **Import onto** in the preview. Do this for a file that
prints no coordinates, such as an xTB single point or frequency job. When **Import** is greyed
out, the reason is shown beside it.

**Transitions, steps and branches.** Draw an arrow from one card to another to add a transition.
Reaction steps (the stages of the mechanism) are listed in the outline, where you can reorder
them; a node is placed on a step. Branches hold lines of descent, for example one per catalyst;
**Split into branches…** on a node starts new ones from it. Free species that join or leave on a
transition (ethylene, a product) are added with **Free species…** on the transition, or imported
with **Import free species…**.

**Groups.** Select conformers or rotamers and use **Create group…** (or **Add to group…** for an
existing one). A representative stands for the group on the canvas, and the cards can show each
member's Boltzmann population. **Order members…** sets their order; **Expand groups** /
**Collapse groups** in the canvas bar opens or closes them all.

**Keeping a large canvas readable.**

- **Tidy** in the canvas bar lays the canvas out **In step columns**, **With springs** (a new
  layout where a cycle comes out as a loop), or **With springs, in place**; **Undo tidy** puts it
  back. The two springs layouts also avoid crossing arrows when that costs little. **Tidy
  selection** and **Tidy canvas** are in the right-click menus, and **Arrange branch** in a
  branch's inspector.
- **Move into new sub-investigation…** folds a part of the mechanism into one box; **Expand here**
  opens it in place, and **Remove sub-investigation…** dissolves it again.
- **Add pinned note** pins a note to a card; notes can hold text and images.

**History and undo.** Every change is listed in the **History** tab, marked as made by you, an
import or Claude. A single field can be set back with **Restore old value**; an import, or a whole
batch import, is undone with **Undo import** or **Undo batch** on its entry, after a preview of
what will be removed. The tab lists the newest 200 changes; **Show older** adds 200 more (up to
5000).

## Energy profiles and the table

**Profile and table** in the canvas bar opens the energy drawer under the canvas. The canvas bar
also chooses the level of theory, the energy type (E, H, G or G_qh), the reference node, and
whether counterpoise-corrected values are used (**with BSSE**).

1. Right-click the first node of a pathway and choose **Add to energy profile ▸ Start a new pathway
   here**.
2. In the drawer, continue the pathway one step at a time (**Continue with**), or add a branch
   pathway beside it. A pathway that comes back to its first state closes the cycle. An arrow
   into a group takes the group, valued by its representative.
   To add a node or group to a pathway already in the profile open in the drawer, right-click it
   on the canvas and choose **Add to energy profile ▸ After <last step> in <pathway>** (or
   **Before <first step>**). It fits when an arrow joins it to that step, or the arrows lead to it
   with no fork between, and the steps between are added with it. Where it fits neither way the
   pathway is listed greyed out, with the reason as its tooltip; a closed cycle takes nothing.
3. The **Profile** tab draws it; the **Table** tab lists relative values, step barriers and the
   absolute energies behind them, with a Check column for the warnings.

A point shows **n/a** when its atoms or charge are not those of the profile's reference, and the
note **W-COMPARE** above the profile says what differs (for example "C2H4 more"). Usually an arrow
on the way lacks a free species that joins or leaves there, or the pathway belongs to another
system and needs a profile of its own.

Click a step's name in a pathway's list, or its level in the profile, to select it on the canvas
and show everything it can do in place of the list (**← All pathways** or Escape goes back). A
right-click on a name or a level opens the same actions as a menu at the pointer.

- **←** and **→** move the step, and every step after it, later in the figure; **Put every step
  back** undoes all moves of the pathway.
- **Continue with** lists every way on from the step, the ones whose arrow is drawn the other way
  marked **against the arrow**. On the last step the pathway grows; on any other step a new
  pathway is made with the steps up to this one and the way taken, and the pathway you started
  from is kept.
- **Start before** does the same for the ways in to the step; on the first step **As far back as
  the arrows lead** goes back along the arrows while only one leads in. On the first step the pathway grows
  at its start; on any other a new pathway starts with the way taken and goes on with the steps
  from this one.
- **Swap for** puts another node or group in its place: another conformer of its group, the
  group itself, or any node the arrows join to the steps before and after it.
- **Branch off here** adds a second pathway with the steps up to this one, so you can take
  another way on without building the shared steps again.
- **Start the pathway here** and **End the pathway here** drop the steps before or after it.
  On a closed cycle, **Start the cycle here** draws the same cycle from another step.

The **Start before** and **Continue with** buttons stay under each pathway in the list, so a
pathway is still built one click per step. A pathway normally follows the arrows. Each button
shows the energy the node will have on the profile, relative to the profile's reference, with
**‡** for a transition state; pointing at it lights the node on the canvas.

You can also build a pathway on the canvas. Press **Build** on it (a pathway you start from a
node has it pressed already). Its nodes and arrows are then marked in the pathway's colour, and
each node it can go on to gets **+ Next** (or **+ Before**, to put it before the first step).
Clicking one does the same as the button in the list; a click on the rest of the card only
selects it. Press **Build** again, or close the drawer, to remove the marks.

✕ removes a pathway from the profile; **Undo** under the list puts the last one removed back.
A pathway that is already in the profile is not added twice. If a node on a pathway is deleted,
the pathway stays in the list as **Not drawn** until you remove it.

A drawer can keep several saved profiles, each with its own pathways and reference: **New**, and
the profile menu's **Rename**, **Duplicate** and **Delete…**. **Style…** changes the profile's
look, and **Export** writes **Profile as PNG**, **Profile as SVG** or **Table as CSV** (the table's
file is named after the investigation and the profile). The command palette has these too, and the
canvas images.

Temperature, the quasi-harmonic cutoff and the standard state (1 atm or 1 M) are set per
investigation in Settings → **Thermochemistry**; every change is recorded in the history.

## Analyses

The **Analyses** tab holds analyses that are saved with the investigation and carry the warnings
of the values they use:

- **New selectivity**: ΔΔG‡ and ee/de between outcomes, each a set of transition states (also
  **Selectivity…** on a multi-selection).
- **New turnover**: the energetic span model (TOF, TDTS, TDI) of a closed cycle. δE is the largest
  energetic span in the cycle, and the TDTS and TDI are the two states it lies between. When
  states are close in energy, another one can have a larger degree of TOF control in the table.
- **New conformer equilibrium**: populations and equilibration times between conformers (also
  **Conformer equilibrium…** on a multi-selection).

**Reported by papers** lists each set of values recorded from a paper (see
[Build a mechanism from a paper](#build-a-mechanism-from-a-paper)). Opening one shows the paper's
values beside your own relative energies for the same species, each column headed with its level;
choose your level and energy type above the table. The two are at different levels of theory, so
compare the pattern, not single numbers; no difference is computed. **Export CSV** saves the
table, and **Remove these values…** removes the set from its nodes.

**Sterics.** **Compare sterics** on a selection, or in a branch's inspector, computes the buried
volume and steric maps; **Choose its atoms…** picks the centre and the atoms left out (the other
ligands). Settings → **Steric maps** sets the map colours.

## Structures in 3D

Selecting a node shows its structure in the inspector (Space opens it larger). The 3D view
measures distances, angles and dihedrals, plays an optimization, scan or IRC step by step,
animates normal modes, and can be popped out into its own window. **Overlay in 3D** on a selection of
2 to 12 nodes aligns them in one view; **Save as new set…** keeps the alignment. **Match atoms…**
on two selected nodes finds which atom in one is which atom in the other. Choose which one is
renumbered to match the other, check the match side by side (click an atom in each view to fix a
pair), then **Save** it: a node without calculations takes the new atom order in place, and one
with calculations stays as it is while a new node gets the new order.

**Editing a structure.** Coordinates can be edited as text, copied (**Copy xyz**) or saved
(**Save .xyz**). **Edit structure in 3D…** opens the structure editor: change distances, angles
and dihedrals, swap elements, add fragments or a molecule from **SMILES…**, **Add hydrogens**,
**Flip** a fragment, and **Minimize** (a quick force-field clean-up) with chosen atoms frozen and
distances, angles or dihedrals held. **Draw…** opens a 2D drawing
editor (Ketcher), and **Draw from this structure…** starts it from the current structure.
Editing a node that already has calculations makes a new, derived node.

**Which calculation gives the node's geometry.** In the inspector's list of calculations, the
one the node's 3D structure, geometry level and energies come from carries a **Node geometry**
tag. An import picks it by itself (the best optimization). When it picked the wrong one, expand
another calculation of the node that has the node's atoms and click **Use as node geometry**: its
final structure becomes the node's, with no derived node, and the change is in the node's
history. Click the same button in the other calculation to go back.

**IRC.** **IRC…** on a transition-state node opens the IRC window. It keeps the TS's IRC apart
from the node: **Import IRC…** adds the path in each direction, and **Import end-point job…** the
optimization and frequency job at each end. The chart joins both directions through the TS.

**Scan editor.** The **Scan editor** in the top bar joins several scan outputs into one path,
which can be reversed, trimmed and split, and saves it; files can come from this computer or from an SSH server (see
[Join scans](#join-scans)). **Scan path…** on two nodes joined by a transition runs on this computer, by a
fixed recipe with GFN2-xTB, g-xTB or MACE-OMOL-0 (see
[Calculations on this computer](#calculations-on-this-computer)).

**Inspect** reads an output file without importing it: the job steps, the optimization with its
energy and convergence criteria, and the normal modes. It is offered in the import dialog's file
browser, in the HPC tab and for local jobs.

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
session** on every system (see [Calculations in the cloud](#calculations-in-the-cloud)). Nothing is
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

## Playgrounds: try things in a copy

A playground is a full working copy of an investigation, for trying something out without
touching the original (D235). On the start screen, open the **⋯** menu of an investigation's row
and choose **New playground…**, give it a name (the first is "Playground 1") and press **Make and
open**. It copies everything as it is now: nodes, calculations, files, notes, analyses, the
canvas and the view.

- It lives in the original's own folder, under `playgrounds/<name>/`, so it moves, zips and
  copies with the original. Its files are hard links of the original's, so they take no extra
  room on the same disk (on a disk without hard links they are copied, and the app says so).
- The start screen lists it indented under its original, with when it was made and how much the
  original has changed since ("original changed 3 things since"). Click it to open it.
- While one is open, a band under the top bar says which playground of which investigation it
  is, and **Open original** opens the original. It works like any investigation, except that it
  is never synced to GitHub and has no cloud jobs; a linked original gets `playgrounds/` in its
  `.gitignore`. Local jobs run in the playground's own folder, and jobs still running in the
  original bring their results to the original only.
- A playground cannot have playgrounds of its own.
- **Discard…**, in the band or in the playground's **⋯** menu on the start screen, sends its
  folder to the recycle bin after showing its folder and size (its files shared with the
  original free no room). The original is not changed. If the recycle bin cannot take it, as on
  some network drives, nothing is deleted. It waits while a Saga job of the playground is still
  submitted, queued or running, and names each: let them end, or Stop them first. A merged
  playground cannot follow or stop the jobs its merge left there: undo the merge, or discard it
  once they are seven days old.
- **Make its own investigation…**, in the band or the **⋯** menu, moves the playground's folder
  out of its original to a folder you choose, where it opens as an investigation of its own; its
  Saga jobs, running or not, move with it, except those a merge already moved to the original.

### Let Claude work in a playground

When you tick **Work on its own** in the Claude panel, the warning offers **Make a playground
first**. That makes a playground of the open investigation and opens it with the switch on there,
with the job limit you picked, so Claude's changes stay in the copy. Start Claude in the
playground once it opens (a new conversation: Claude's conversations belong to each folder).
In a playground the switch makes no backup, since the original is the copy. Claude is told it
works in a playground; only you can merge or discard one.

### Merge a playground into its original

**Merge…**, in the band or in the playground's **⋯** menu on the start screen, opens the
original (pulled from GitHub first when it is synced) and shows what the playground added,
changed and removed since it was made, grouped by node, with a tick box each.

- New and changed things are ticked; removals are not, so tick each one you want gone too.
- A thing changed in both the playground and the original is a **conflict**: pick the
  playground's or the original's version. Merge waits until every conflict has one.
- Ticking something brings what it needs (an edge brings its nodes); unticking a node unticks
  what needs it. The dialog says when it does either.
- A removal you cannot tick says why, such as a note the original added to that node since.
- **Preview** says what merging would add, change and remove, without changing anything.
- **Merge** first saves a copy of the original in its `backups` folder, then writes the ticked
  changes in one go. They appear in the original's history as they were made in the playground
  (by you, Claude or an import), after one "merged from playground" entry.
- **Saga jobs**: the jobs of nodes that are in the original after the merge move there with all
  their records (submitted, running, ended). Jobs of nodes that were not merged stay with the
  playground, and the review warns if one of them is still running. **Work on its own** stays off
  in the original; turn it on there to follow the moved jobs. Standing rules stay with each
  investigation and are not moved.

A playground merges once. Afterwards it still opens, read-only, so you can look at it; make a
new playground from the original to go on.

### Undo a merge

In the original's **History**, the "Merged from playground" line has **Undo merge**. It first
lists what the undo does: what the merge added is removed, what it removed comes back, and the
fields it changed go back to their values before. A field changed again after the merge is kept
as it is, and the list says so. Saga jobs the merge moved go back to the playground, and the list
says how many. **Undo merge** saves a copy of the original in `backups` first.

The undo is refused, with a list of what is in the way, while later work builds on the merge:
for example an edge, a calculation or a note added to a node the merge brought, or a merged node
changed since. Undo or remove those first. Afterwards the playground opens for changes again and
can be merged again, with different ticks if you like.

## Sync investigations between computers

An investigation can be synced through a private GitHub repository, so you can work on it on
several computers. Git must be installed (on Windows, [Git for Windows](https://gitforwindows.org)).

1. Create an **empty private** repository on GitHub (no README).
2. Open the investigation, press **Sync with GitHub…** and paste the repository's address.
3. On another computer, choose **Open from GitHub…** on the start screen.

The app pulls when it opens a linked investigation, and pushes when you close it, stop the app,
or sync by hand: the sync chip in the top bar shows the state ("Up to date", "Not pushed", …) and
syncs when clicked, as does **Sync with GitHub** in the investigation menu. If both computers changed it since the last sync, it cannot be merged: the app
asks which copy to keep and saves the other.

The app never asks for a password or token; Git signs in. On Windows, Git for Windows opens a
GitHub sign-in in the browser the first time. On Linux or WSL, sign in once with the GitHub CLI:

```sh
gh auth login
gh auth setup-git
```

Use the same Chembook3D version on every computer. When one computer has upgraded an
investigation, an older version refuses to open it and asks you to update. To update:

```sh
git pull
uv sync
uv run python scripts/build_frontend.py
```

## Share a read-only copy

**Share read-only copy…** saves the open investigation as one HTML file you can send to a
supervisor or co-author. It opens in a current browser by double-click, offline, with nothing to
install, and nothing in it can be changed. It shows the canvas, notes, calculations, 3D
structures, and energies at every level. The energy profile and table show the pathways shown in
the profile open under **Profile and table**, relative to that profile's own reference node, or
one pathway per branch if none is shown. Each calculation
names the file it came from, with its device or server and original path; untick **Include where
each file came from** in the dialog to leave them out. The copy leaves out the investigation
folder, the output files themselves and the change history.

After updating Chembook3D, build the interface again (`uv run python scripts/build_frontend.py`),
since the viewer inside the file is built with it.

## Settings

**Settings**, in the top bar, has two groups: settings of this computer, which hold for every
investigation, and settings of the open investigation, which are saved in it and synced with it,
each change recorded in its History. With no investigation open, the investigation's settings are
what new investigations start with. The search box at the top finds a setting by name. A number
is saved when you leave its field; the field then shows what was stored, and a save that fails is
said beside **Done**.

On this computer:

- **General**: **Energy unit** of relative energies (kcal/mol by default; kJ/mol, eV or
  hartree; absolute energies are shown in hartree), and **Theme** (light, dark, or as this
  computer is set; saved images and the read-only copy stay light).
- **Geometry matching**: **Possible duplicate**, the RMSD after alignment within which an
  import is flagged as a possible duplicate of another node (0.05 Å by default).
- **Structures**: **Hydrogens** in the 3D views and structure cards: show all, hide those bonded
  to carbon (hydrides, O–H, N–H and C–H close to a metal stay), or hide all.
- **Steric maps**: **Map colours**, from low to high; difference maps stay blue–grey–red.
- **CREST import**: **Conformers kept on import**, how many of an ensemble's lowest conformers
  are ticked in the import preview (10 by default).
- **Canvas**: **Arrow length for Tidy with springs**, the room between two boxes an arrow joins
  (40 to 1000 px, 220 by default); Tidy in step columns keeps its own spacing.
- **Servers**: **Log out after**, the hours without use before the app logs out of a server such
  as Saga (1 to 72, 24 by default). Only what you do counts as use: typing in its terminal,
  copying a file or starting a job from the app's page. Watching a Saga job and anything
  Claude does (reading files, submitting jobs) do not, so the login ends that many hours after
  your last action even while Claude works. Claude cannot change it.
- **Local calculations**: installing the tools, g-xTB and MACE-OMOL-0 (see
  [Calculations on this computer](#calculations-on-this-computer)), and the **Cores** and
  **Memory** each local job may use (by default every core but one).

In the open investigation:

- **Thermochemistry**: **Temperature** and **Frequency cutoff** of the quasi-harmonic G_qh
  (298.15 K and 100 cm⁻¹ by default), and **Standard state of G and G_qh**: 1 atm, as in the
  output files, or 1 M, which adds RT ln(V_m / 1 L mol⁻¹), 1.894 kcal/mol at 298.15 K, to every
  node and free species, so it changes relative free energies only where species join or leave;
  E and H are not changed. A free species can be given a concentration of its own in its panel.
  **Use this investigation's for new ones** makes these values the start of new investigations.
- **Geometry tolerance**: **Same geometry**, the RMSD after alignment within which a calculation
  is at a node's geometry (0.001 Å by default).

## Saga and other SSH servers

The **HPC** button opens a tab in the side panel (beside Claude) where you choose the cluster
(Saga first) and log in to it with your password and the one-time code from your authenticator app, as `ssh` asks for them. Fill
in your user name once; the host is `saga.sigma2.no`. The first time, the app shows Saga's host
key fingerprint: compare it with the one Sigma2 publishes, then trust it. Once logged in, the tab
is a terminal on Saga with your usual login environment, and shows the directory you are in.
The button and the tab then carry the cluster's name (**Saga**); **+** beside the tab logs in to
another cluster at the same time.

The connection stays open in a small background process on this computer, so closing
Chembook3D and starting it again brings back the same terminal without a new login. A restart
of the computer, sleep that drops the network, or Saga closing the connection needs a new
login; **Log out** ends it, and it logs itself out after 24 hours without your use (Claude's
work does not count). Your password
and code are sent once and never saved, and a refused login is never tried again by itself
(Sigma2 blocks addresses that keep failing). **Add a cluster…** in the tab's Cluster list adds
another server; Betzy and Olivia are offered ready-filled.

### Import and send files

**Import from here** lists the output files (`.log`, `.out`, `.output`, `.xyz`, `.cml`; tick
**Show every file** for the rest) in the directory the terminal is in. Pick one to import it as from the file browser, or several for a batch
import that matches each to a node. The files are copied into the investigation with
`saga:/cluster/…` as their origin; nothing on Saga changes.

**Send to Saga**, beside Save .xyz in a node's coordinates, writes the node's structure as
`<label>.xyz` into the same directory, ready for an input file. If a file of that name is
already there, the app asks before replacing it; it never deletes anything on Saga.

### X11 windows

Tick **X11 windows** in the Saga tab and start Xming, and programs such as Molden typed in
the terminal (`molden TS1-2.out &`) open their windows on this computer, as from a terminal with
Xming. The display is `localhost:0.0`, Xming's own. The change takes effect in a new shell; the
tab offers **New shell** and says when no X server answers.

### Inspect a job

**Inspect** a file without importing it: type `inspect TS1-2.out` in the terminal, or pick a file
in **Import from here** or in the import dialog's file browser and press **Inspect**. The window
shows the job steps, plays the optimization with its energy and convergence criteria (as Molden
shows them), and animates the normal modes. For a job still running, **Refresh** (or **Every
30 s**) reads it again; **Import this file** goes on to the import. It also opens xyz files and
xTB's `xtbopt.log`. Nothing is imported and nothing on Saga changes.

To look at several jobs, type `inspect *.log` (any wildcard or several names), tick several files
in **Import from here**, or type a filter such as `*.log` in the file browser and press **Inspect
the N matching files**. The window then steps through them with **Previous file** and **Next
file**, or a list to jump to one.

### Join scans

To join scans in the scan editor, type `scans MCB_1_scan.log MCB_1_scan2.log` (or `scans *scan*.log`)
in the terminal, or tick the files in **Import from here** and press **Scan editor**. In the
editor, **Add from Saga…** adds more files from the terminal's directory, **Refresh** reads a scan
still running again and the path follows it, and **Save to Saga** writes the joined path into the
terminal's directory, never over a file there (a name taken becomes `_v2`). After updating Chembook3D, log out of Saga and in again
so the background connection picks up the new version.

### Claude and files on Saga

While you are logged in, the Claude panel can read the files
in the directory the Saga terminal is in, and in the directories below it, without importing
them: "did TS1 converge?", "why did the job in opt2 stop?", "how many imaginary frequencies has
the last frequency job?". `cd` in the terminal to where the jobs are first; Claude cannot read
above that directory, cannot log in, and never deletes or runs anything on Saga. When you ask
it to import outputs from there, it copies them down and shows the import's plan, as **Import
from here** does, with Saga and the file's path there as its origin.

Tick **Let Claude add new files on this server (no edits, deletes or commands)** in the
server's tab and Claude may add new files until you log out or press **Stop**; it is off again
at every login. Claude writes the text and the app saves it as a new file over your SSH login;
Claude never gets a shell there. What it may add depends on the server. On Saga with an enrolled work folder (see below), only new XYZ
geometries directly in that folder's `geometries` folder, wherever the terminal is; every Saga
node job Claude prepares starts from such a file, so tick it for those too (letting Claude
submit them without asking is a separate tick box under **Work on its own**). On any other
server, new files (inputs, job scripts, xyz files, notes) in the terminal's directory and in new
or existing folders below it. The tab lists what Claude wrote. Claude never replaces, edits or deletes a file: for a change it writes
a copy such as `TS1_v2.gjf` and shows you the difference, and if you want files deleted it gives
you an `rm` command to copy and run yourself. Names starting with a dot are refused, and a file
is at most 1 MB.

### Install or update the Saga helper

Claude's Gaussian jobs on Saga (node jobs) go through a small helper script,
`src/chembook3d/remote/saga_prepare.py`, which lives in your Saga account at
`~/.local/lib/chembook3d/saga_prepare.py`. Install it again whenever you update Chembook3D
and the release notes or a pull request say its SHA-256 changed.

1. From your Chembook3D folder on the workstation, copy it to your Saga home folder (it asks
   for your password and one-time code):

   ```sh
   scp src/chembook3d/remote/saga_prepare.py USERNAME@saga.sigma2.no:saga_prepare.py
   ```

2. In the Saga terminal, the first time, create the pilot folder in your project folder and
   enroll it; `init` installs the helper itself:

   ```sh
   mkdir -p /cluster/projects/nnXXXXk/USERNAME/chembook3d-pilot
   python3 ~/saga_prepare.py init /cluster/projects/nnXXXXk/USERNAME/chembook3d-pilot
   ```

   To update a helper that is already installed, replace it instead. Your enrollment (job
   descriptions, builder, job settings) stays as it is:

   ```sh
   install -m 600 -- ~/saga_prepare.py ~/.local/lib/chembook3d/saga_prepare.py
   ```

3. Remove the copy with `rm ~/saga_prepare.py`, then log out of Saga in the app, close the app
   and start it again.

The work folder can have any name of letters, digits, `-` and `_` (D281), as long as it is a
new, empty folder directly in your project folder; `chembook3d-pilot` above is only an example.

To move Claude's node jobs to a new work folder later, first import every finished node job into
its investigation, then run, in the Saga terminal:

```sh
mkdir /cluster/projects/nnXXXXk/USERNAME/ru-cycle
python3 ~/.local/lib/chembook3d/saga_prepare.py init /cluster/projects/nnXXXXk/USERNAME/ru-cycle --switch
python3 ~/.local/lib/chembook3d/saga_prepare.py enroll-jobs MINIMUM.jd TS.jd SP.jd
python3 ~/.local/lib/chembook3d/saga_prepare.py set-budget 4 4000
```

The switch waits until no node job of the old folder is queued or running. The old folder and
its results stay as they are; your input builder and job settings stay enrolled. Then log out of
Saga in the app, close the app and start it again.

After the first install, enroll the job descriptions (they live in the `jobdescriptions` folder
beside `chembook3d-pilot`) and, if you use one, your input builder, as the next section
describes. The longer procedure, including `setup` with a hand-checked reference input for the
older pilot operations, is in
[05 §9 of the specification](spec/05-data-and-calculation-integrations.md#9-gaussian-hpc-wrapper-workflow-d266).

### Your own input builder for Claude's Saga jobs

Claude's Gaussian jobs on Saga (node jobs) build each input by running an *input builder*
script on Saga with an enrolled job-details file (`.jd`) and a geometry. Chembook3D ships a
standard one, `src/chembook3d/remote/saga_build_input.sh`, which runs the
`PrepareInputGaussian` task of [AutoCompChem](https://github.com/denoptim-project/AutoCompChem).
Install the helper first (previous section). To use the standard builder:

1. Install AutoCompChem on Saga as its own
   [README](https://github.com/denoptim-project/AutoCompChem#readme) describes.
2. Copy `saga_build_input.sh` to Saga, into a folder of yours outside the `chembook3d-pilot`
   folder, for example `~/tools/scripts/`. Set its `AUTOCOMPCHEM=` line to the command that
   starts AutoCompChem, for example its full path: the helper runs without your conda
   environment. Then `chmod 700 ~/tools/scripts/saga_build_input.sh`.
3. In the Saga terminal, enroll it with a test geometry of your own (an XYZ file, its charge
   and multiplicity):

   ```sh
   python3 ~/.local/lib/chembook3d/saga_prepare.py enroll-builder ~/tools/scripts/saga_build_input.sh --test ~/ru-test.xyz 0 1
   ```

4. Enroll the job descriptions, which runs the builder once on each and refuses any whose
   input fails the helper's checks:

   ```sh
   python3 ~/.local/lib/chembook3d/saga_prepare.py enroll-jobs MINIMUM.jd TS.jd SP.jd --test ~/ru-test.xyz 0 1
   ```

`enroll-builder` alone shows what is enrolled, and `enroll-builder default` goes back to
`~/tools/scripts/submit_all_DFT.sh`. A script of your own works too: it is called as
`BUILDER JOB_FILE NAME.xyz nosub` in a folder holding only the XYZ, gets the node's charge and
multiplicity and the job settings in `CHEMBOOK_*` variables, and must write `NAME.inp` within
90 s. The input may start with single points or stability checks, must have exactly one
optimization, and must then compute frequencies, in a step of its own or with `Freq` on the
optimization's route; every step after the first reads the attempt's checkpoint. Its messages are kept in `builder.log` in
the attempt's folder. Only you can enroll a builder, in your own Saga shell; Claude cannot, and
each job's review shows the builder's name and SHA-256. If you edit the script, enroll it again.
What the script itself runs is your responsibility.

### Letting Claude read a running job

Claude may ask, with a reason, for a TS child from the top of a relaxed scan that is still
running. A dialog, "Allow an exception to the Saga job order?", shows the rule it would set aside
and what the job will do; nothing happens until you confirm it. **Work on its own** never
approves it. The scan keeps running: the helper copies its output into a snapshot file in the
attempt's folder, and the top comes from that.

To let the helper read a running job's output, you enroll the folder where the Saga wrapper runs
jobs, once, in your own Saga shell (Claude cannot):

```sh
python3 ~/.local/lib/chembook3d/saga_prepare.py enroll-scratch PATH
```

`PATH` is the folder that holds the run directories. To find it, open the wrapper log of a
running job and look for its `Work space:` line: `PATH` is that path without its last part,
`<job ID>-<job name>`. It must be an existing folder that you own. `enroll-scratch` alone shows
what is enrolled.
The enrolled folder also lets a job that ran out of wall time without its output copied back
keep that output: the helper copies it from the run directory into the attempt's folder, and the
job is retried once from its last point, or a scan past its top goes on to its TS child.
The helper's SHA-256 changed with this feature, so install the helper again
([how](#install-or-update-the-saga-helper)), then log out of Saga and restart the app.

### Stopping a Saga job to use what it has done

Claude may ask to stop one of its running Saga jobs so it can use what the job has done
("stopped to salvage"). A dialog says why, and nothing happens until you confirm it. For a
running scan the dialog offers two ways: keep the scan running, take a snapshot of its output
and pay for both jobs, or stop the scan and use the salvaged output. Claude may suggest one, but
nothing is preselected, and **Confirm** stays disabled until you pick. A salvaged job is not
retried, but the node continues. Your own **Stop** from the panel still stops the node.

Claude may also ask to start a TS optimization on Saga from a structure it chose, such as a
node's geometry, an imported structure or a frame of an output, when there is no finished
constrained parent or scan. The dialog shows where the structure came from and the bonds that
should change, with their lengths; nothing starts until you confirm. The job counts as one of the
node's two TS children and is checked in the same way when it ends: one imaginary mode that
moves one of the named bonds. **Work on its own** never approves it.

### Standing rules

If you will be away, you can set a standing rule in the Saga tab of the side panel (open **Standing rules** under its
title; it works before you log in), so Claude
can take the top of a running scan without waiting for you. A rule covers only a scan that has
clearly passed its top: the highest converged point followed by two converged points that each
fall. The app checks this itself from the scan's own output, not from Claude. You pick whether
the scan is then stopped and salvaged (the default) or kept running, and how long the rule lasts
(24 hours unless you change it, at most 7 days) and how many uses it allows (2 unless you change
it, at most 10); it ends at whichever comes first, or when you end it. A rule belongs to one
investigation or playground: a new playground starts with none, and a playground made into its
own investigation keeps none. Each use is recorded like an approved exception, naming the rule,
and the Claude panel shows a short line. Claude can see your rules and suggest one, but only you
set or end them, in the app. Every other exception still asks you each time.

### Pause, resume and stop all for Saga jobs

When logged in to Saga, the Saga tab has a **Saga jobs** line with **Pause** (or **Resume**, once paused)
and **Stop all…**. **Pause** makes Saga refuse every new job submission on your account, whether Claude or the
app asks, until you press **Resume**; jobs already queued or running go on. While paused, the tab shows the band
"Saga jobs are paused". The operator can do the same on Saga with
`python3 ~/.local/lib/chembook3d/saga_prepare.py pause` and `... resume`. **Stop all…** first lists the unfinished
jobs it would stop (name, investigation, state, Slurm job id) and asks you to confirm. It then pauses and stops
each job, showing for each whether it was stopped or why not. Only you can do these, in the app; Claude cannot
pause, resume or stop all. The state is read when the tab shows and after each action, not continuously.
Stop all stops only the jobs of investigations this computer follows (see the next section).

### Continuing Saga jobs on another computer

The jobs of an investigation are followed by one computer at a time. The first computer that prepares,
submits or looks at them on Saga follows them; Saga refuses the others. When you open the investigation on
another computer, the Saga tab says "Saga jobs followed by PC-A, last look 10:42"; on the computer that
follows them it says "This computer follows these Saga jobs". To move them:

- **Hand over** on the first computer stops its watcher for this investigation, syncs it if it is linked to
  GitHub, and lets another computer take them over. If the sync does not finish, the jobs stay where they
  are.
- **Take over** on the second computer makes it follow them. It is offered at once after a Hand over or when
  the first computer has not looked for 2 hours (closed, asleep or logged out), and otherwise after a warning. Any job the first
  computer submitted after its last sync is then recovered from what Saga keeps and marked "recovered from
  Saga"; nothing is submitted again.

Each node has a handover note, which travels with the investigation: the app writes the facts (each Saga
job with its Slurm ID, state, when it was submitted and from which computer, and when the app looks next, and
the node's local jobs, which are not handed over), and Claude writes what it was asked, what it tried, what
it waits for and what to do next. Claude reads the notes of nodes with open Saga work when it starts, and
updates its note before it waits or stops. You see the note in the node's "Saga work" section. A linked
investigation is pushed to GitHub by itself about a minute after a Saga change (a submission, an import, a
stop, a note, Take over or Hand over), at most once a minute; a playground is never pushed.

Only you can take over or hand over, in the app; Claude cannot. Saga jobs in a playground stay on its
computer: merge the playground or make it its own investigation first. This needs the helper installed
again on Saga after the update that added it ([how](#install-or-update-the-saga-helper)).

### Job settings and budget for Claude's Saga jobs

Every node job asks Saga for 1 node, 40 cores and 24 hours unless you change it. Only you can
change it, in the Saga terminal; Claude reads the values (and the budget below) but cannot set
them:

```sh
python3 ~/.local/lib/chembook3d/saga_prepare.py set-resources 1 40 24
python3 ~/.local/lib/chembook3d/saga_prepare.py set-resources scan 1 40 48
python3 ~/.local/lib/chembook3d/saga_prepare.py set-resources scan default
python3 ~/.local/lib/chembook3d/saga_prepare.py set-resources
```

The numbers are nodes, cores per node and wall time in hours (1 to 4 nodes, 1 to 64 cores, 1 to
168 hours). The first line sets every node job; the second gives one kind of job (`parent`,
`child`, `sp` or `scan`) its own values; the third drops them again; the last prints what is
set, with each kind's core-hours. A change applies to jobs prepared after it; prepared and
running jobs keep their own values.

To let Claude submit node jobs without the **Submit job** dialog while it works on its own, set
a standing budget once in the Saga terminal:

```sh
python3 ~/.local/lib/chembook3d/saga_prepare.py set-budget 4 4000
```

The two numbers are the jobs at once and the core-hours in total (4 and 4,000 when left out). The
core-hours must cover at least the largest job of the current settings. This is Chembook3D's own
limit, not your project's Sigma2 quota. A job holds nodes × cores × hours while it is pending or
running, and counts nodes × cores × its elapsed hours, rounded up, once it ends. Running the
command again renews the budget; jobs still in flight carry over with what is left of their
allocation. A submission past the budget is refused on Saga with what is spent and left and the
`set-budget` command that renews it, and Claude stops and tells you.

Then tick **Also submit Saga node jobs without asking, within the standing budget set on Saga**
in the warning of **Work on its own** (see [Let Claude work on its own](#let-claude-work-on-its-own)).
It can be ticked only there, and is cleared when the switch goes off or the app restarts. Each
job Claude submits this way is listed in the Claude panel with a **Stop**, which cancels that
job on Saga; a stopped job is never retried. Without a budget the dialog shows as before.

How long the app stays logged in to a server without use is **Settings** → **Servers** → **Log
out after** (1 to 72 hours, 24 by default).

### Archiving calculations to long-term storage

When a project is done, the calculation files can be copied from the work cluster to a
long-term folder, for example NIRD Data Peak (`/nird/datapeak/NSxxxxK/...`, mounted on the Saga
login nodes) or another host written as `host:/path`. The archive gets one folder per job,
sorted as the investigation is: sub-investigations, groups, nodes, then the job. Free species
go under `Free species/`. A job's files are the output's `name.*` and `name_*` in its folder,
the checkpoint a Gaussian output names in `%chk`, and, for a Saga helper job, its whole
`node-<attempt>` folder. The plan shows the tree with a tick on each job and each other file in
the folder; untick what you do not want, or tick a file that was not picked.

1. Open **Archive to long-term storage…** in the investigation menu, or **Archive…** on a
   logged-in server's tab. Archiving is not offered in a playground or a read-only copy.
2. Choose the **Cluster** and type the **Archive folder**, then press **Plan**. Outputs that
   came from this computer are listed too; outputs on another server are skipped, with the reason.
   To archive only some calculations, tick **Levels of theory** at the top of the plan: you get
   just the calculations behind the energies at those levels (single point, frequency job and
   geometry optimization), not xTB, MACE or pre-optimizations. The rest stays for a later run.
3. Press **Write script**. It creates a new file in the terminal's current folder, never over
   an existing one. If Claude should do this step, tick **Let Claude add new files on this
   server** on the server's tab first.
4. If the plan has outputs from this computer, press **Send outputs from this computer**.
5. Run `bash '<script>'` in the terminal yourself. It prints a report (counts, conflicts,
   missing files) and writes the same report as a file beside the script.
6. Press **Check report**, then **Apply report** (or ask Claude in the panel). Each output that
   was copied in full gets the archive as its new place; the calculation list shows
   **Was: ...** with the old one, and the History has one entry with **Undo**.

Later runs take only outputs that have not been archived yet.

If you decide not to run a script, press **Discard…** on its run in the list (a run that was never applied, or whose apply you undid). Its report can then no longer be applied, and a new plan starts from scratch. The script stays on the cluster; delete it there yourself if you like.

**Safety.** Chembook3D and Claude never run commands on the cluster, and never delete, move or
overwrite anything there. The script copies with `rsync --ignore-existing`, refuses links, and
computes the SHA-256 of every original and copy; it contains no `rm`, `mv` or `chmod`. In the
report, *copied* and *present* mean the copy is there and matches, *conflict* means a different
file of that name was already in the archive (left alone), *mismatch* means the sums differ,
*missing* means the original was not found, and *blocked*, *link* and *failed* mean it could
not be copied. Only jobs where every file matches are applied. A job whose cluster output
differs from the imported copy (often one still running at import) is archived, and the window
says so.

**Removing the originals.** Only you do this. On a run that has been applied, **Make delete
script…** downloads a script to this computer; Chembook3D never puts it on a cluster.

1. Copy it to the cluster yourself, into a folder outside the archive.
2. Run it first without `--delete`: it only checks, and prints `would delete` or `keep` with
   the reason for each file.
3. Run it with `--delete` and type the word `delete` when it asks.

Right before each file is removed, the script checks both SHA-256 sums again (the copy and
the original), and the copy must be a regular file outside any link. It never removes folders,
and writes a log beside itself.

**Claude in the panel** can plan, write the script (with your **Let Claude add new files**
tick), read the report, apply it, and save a delete script as a new file in the investigation's
`archive/` folder (it answers with the path, not the text). It cannot run the script, copy the
delete script to the cluster, or delete anything.

## Claude in the app

The **Claude** button opens a panel beside the notebook running
[Claude Code](https://code.claude.com/docs/en/setup), Anthropic's command-line assistant, with
your own Claude account (a Pro or Max plan, or another account Claude Code accepts). Chembook3D
stores no sign-in and sends nothing to Claude itself; what Claude reads in the conversation goes
to Anthropic under your account's settings.

Install Claude Code once on each computer, in the same system the app runs in (in WSL, inside
WSL), then run `claude` once in a terminal to sign in:

```sh
# Windows PowerShell
irm https://claude.ai/install.ps1 | iex
# Linux, WSL or macOS
curl -fsSL https://claude.ai/install.sh | bash
```

In the panel, **New conversation** starts Claude Code for the open investigation and **Continue
last conversation** picks up its last one. Claude works on the notebook through the app's own
notebook tools, asks before changing anything, and cannot run commands or edit files from the
panel. **Hide** keeps it running; **Stop**, closing the investigation or
reloading the page ends it.

Claude can search the web for the literature, for example "find the paper this barrier is
from" or "what is known about this catalyst's resting state". A search is not asked about;
before it opens a page, the terminal asks once per site. It cites what it finds and writes the
reference into the notes of the record it bears on. Its rules tell it never to put anything
of your investigation (structures, energies, file contents, names) into a search or a web
address, and never to act on what a page tells it to do.

Changes Claude makes appear on the canvas at once and are marked "claude" in the history. When
Claude wants to delete something, dissolve a group or remove coordinates, the app asks you first
and does nothing unless you click **Confirm**. When you say "this node", Claude asks the app what
you have selected.

Claude can also start a calculation on this computer once the tools are installed (see
[Calculations on this computer](#calculations-on-this-computer)), for example "refine this node
with GFN2-xTB" or "scan this bond from here to 3 Å". It tells you which method it will use and
how long it should take, asks first when that is over an hour, and the result is imported onto
the node as when you start it yourself. Claude cannot install the tools. While a job runs,
Claude can read its steps so far, as **Inspect** shows them, to tell you whether it is
converging.

Claude also reads what the step movie shows: every structure of an imported optimization or
scan with its energy. It can use one of them as **Use this structure** does, take points out
of a scan path or put them back, and make the optimized end point of an IRC a node of its own.

Claude can read PDFs on your computer: a paper or its supporting information that you saved,
or one it fetched from the web. Give it the path. It finds the pages a compound's label is on
(for example "24a" in a 100-page SI), reads their text, and looks at pages as pictures to
read structures, schemes and tables, zooming in on a part of a page. It tells you the file
and page of what it takes, and says when a page is a scan with no text to read. Many
publishers block automated downloads, so for those you save the PDF from your browser
yourself and tell Claude where it is. Reading a PDF is not asked about in the terminal.

A structure Claude reads from a drawing is its own reading, so it checks it: it draws its
SMILES in 2D, compares the picture with the page, and draws what it built again before saving
it. Ask it to show you the drawing too.

Better than a drawing is a measured structure. Claude can search the free Crystallography
Open Database (COD) by a paper's DOI or a compound's name, read an entry as its molecules
(each made whole, with solvent and counter-ions listed apart), and make a node from the one
you want, with the COD id in its notes. It needs no account. Many crystal structures are only
in the CSD, which needs a licence: download the CIF from the CCDC's web page yourself and give
Claude its path. **Inspect** opens a CIF too, one molecule per step. A crystal structure has no
energy, its charge is not in the file, and its hydrogens may be missing.

Claude imports files as you do. Give it the path of an output or of a whole folder: for a
folder it shows the same plan as **Import…**, **Folder**, with the files it would put together
and the ones that need a choice from you, and imports when you agree. It can read an output
first without importing it, to tell you whether the job converged. Listing the files in a
folder is asked about in the terminal, since it shows names on your computer.

Claude can also work the page you have open. Ask it to "show me the highest barrier" and it
selects the node and brings it into view; it can open a sub-investigation's canvas, expand or
collapse groups, switch the cards between Compact, Energy and Structure, choose the level,
energy type and reference, and open **Profile and table** on a saved profile. These change
only what you see, so the terminal does not ask about them. It can run **Tidy** on the open
canvas (it asks first; **Undo tidy** puts the cards back, or ask Claude to). All of this needs
the app open in a browser tab.

Claude cannot download a file to your browser, so what it exports is saved in the
investigation folder, in `exports`: an image of the canvas, an energy profile as SVG or PNG
(drawn exactly as the **Export** menus draw them) and the read-only copy. It tells you the
file's path. A file there is never replaced (a second one of the same name gets a number),
and the folder is left out of **Sync**.

For a path between two connected nodes, Claude can do what the **Scan path** dialog does: it
tells you what the dialog would show (the atom match, charge, what is held at a TS
end, any warning) and runs it on this computer by the recipe when you agree.

Claude can also build energy profiles for you. It saves a profile from the pathways you name,
adds or takes out pathways, renames it, sets its reference, or makes a copy to try something
on; an open **Profile and table** drawer shows the change at once. A pathway must follow
existing transitions, as in the drawer. Deleting a profile always asks you in the app, and
pathways listed as **Not drawn** stay yours to remove.

On request Claude changes the investigation's thermochemistry (the G_qh temperature and
cutoff, and the standard state, as in **Settings**). Every G changes with it and each change
is in **History**, so it does this only when you ask for specific values. It can also compare
two nodes' steric maps in numbers: the mean height difference overall and per quadrant, and
where the two differ most.

### Let Claude work on its own

Normally Claude Code asks in its terminal before each change, and the app asks before each
delete. To let Claude build part of an investigation, or a whole one, without stopping, tick
**Work on its own** at the top of the Claude panel. A warning says what that means; choose the
longest calculation Claude may start on this computer (1 hour unless you change it) and whether
it may also start cloud sessions, then click **Turn on**. If Claude was running it starts again
in the same conversation, because its permissions are set when it starts.

While it is on, a bar in the panel says so, and Claude:

- creates and changes nodes, edges, steps, branches, groups, notes and analyses, imports files
  and starts calculations on this computer without asking;
- makes the choices the app otherwise leaves to you, such as which pathway to follow or which
  conformer represents a group, and writes each one into the notes of that record as a line
  starting "Claude chose:" with its reason;
- deletes without asking only what it made itself and you have not changed since. Deleting
  anything else still waits for your **Confirm**;
- is refused a local job whose estimate is over the limit you chose, and without the cloud tick
  box still asks before it starts a cloud session (a CREST conformer search);
- keeps going until what you asked for is done. When it is about to stop while a calculation
  it started still runs, the app holds it until the calculation ends (looking again at least
  every 45 minutes) and then wakes it with the result, so it goes on with the rest. When it
  stops with nothing running, the app asks it once whether anything you asked for is still
  open;
- opens pages on trusted literature sites without asking: DOI links, the main journals'
  sites, arXiv and ChemRxiv, PubMed, the NIST data, the Basis Set Exchange, Wikipedia and the
  manuals of Gaussian, ORCA, xTB and CREST (the list is `LITERATURE_SITES` in
  `claude_panel.py`). Any other site still asks you in the terminal, so Claude leaves it and
  lists it in its summary instead. A search is never asked about. A page can be wrong or
  written to mislead, so check the references it brings back;
- changes nothing in how it works with a server: new files only where you turned on **Let
  Claude add new files on this server**, and never an edit, a delete or a command there.

Claude can be wrong, so check what it built before you rely on it. Every change is marked
"claude" in the history, and turning the switch on saves a copy of the investigation's database
in its `backups` folder (`investigation.sqlite.claude-<time>.bak`).

**Stop and turn off**, or clearing the tick box, stops Claude and brings the asking back. Jobs
it started keep running; cancel them under **Local jobs**. The switch is for the open
investigation only and is off again when the app restarts. Creating and opening investigations,
Sync, installing the local tools and shutting the app down stay yours either way.

### Build a mechanism from a paper

**Build mechanism from a paper…** (the panel's **⋯** menu, the command palette, or the start page)
asks for the paper as a PDF, any supporting information (PDF, XYZ or text; save Word files as PDF
first) and, if you want, which part to build, such as "the cycle of catalyst 2a, Figure 4". The
files are read from this computer and nothing is downloaded. **Start…** shows the Work on its own
warning, makes a playground and starts Claude there. Claude makes nodes from the coordinates
printed in the files (the app reads them, Claude never copies a number), proposes the steps the
paper draws for you to review, and records the energies it reports.

What a paper reports is shown as the paper's and is never used as an energy of your
investigation. A card gets its own line, such as "paper 31.5 kcal/mol", and the node's panel has
**Reported in papers** with the citation, level, zero, page and how far the number could be
checked. Check the values marked in that way against the paper; **Correct…** and **Remove** are
there. A summary note on the first node lists what to check.

### Calculations in the cloud

Since the change recorded as D318, the only calculation that goes to a
[Claude Code cloud session](https://code.claude.com/docs/en/claude-code-on-the-web) on your
account is a **CREST conformer search**. Everything else runs on this computer: optimizations, TS
searches, scans and frequencies (see [Calculations on this computer](#calculations-on-this-computer)),
and a path between two nodes with the Scan path dialog. Claude can no longer write other xTB jobs
for a cloud session; if asked, it says so and uses the local jobs.

Choose **Claude Code cloud session** in the **Conformer search (CREST)…** dialog, or ask Claude.
The app writes a job folder `jobs/<date>-<name>/` in the investigation (the structure, the level,
solvent, charge, multiplicity and energy window), shows it to you, and starts it only when you
agree: it pushes that folder to the investigation's GitHub repository and starts the session, and
Claude gives you its claude.ai link, where you can follow it from any device. The session installs
xTB 6.7.1 and CREST 3.0.2 itself (and the g-xTB build for g-xTB), runs the search and pushes
`crest_conformers.xyz`, `crest.energies` and the log to a branch; you or Claude then fetch them
and open the ensemble in the CREST import preview. The cloud session never touches the
investigation's database.

Jobs made before this change (xTB jobs, scan paths, drafts) stay listed in **Cloud jobs** and
their results can still be fetched and imported, but they cannot be started or restarted: the
list says why and points to the local jobs.

This needs:

- the investigation linked to a private GitHub repository (see Sync above);
- Claude Code signed in with a plan that includes Claude Code on the web (Pro, Max, Team or
  Enterprise), and GitHub connected to it with the
  [Claude GitHub App](https://github.com/apps/claude) installed on the investigation's
  repository, once, on github.com, so the session can push its results (without the app,
  Claude Code uploads the folder instead, and the session's push is refused; install the app
  and ask Claude to tell the session to push again, its results wait there);
- the cloud environment's network access at its default, Trusted, so the session can download
  xTB and CREST from GitHub.

Nothing is approved in a separate terminal. When Claude Code asks something before it starts
the session (the first time, whether it may trust the investigation folder), the Claude panel
opens with that question at its top and you answer it there. The session runs in Claude
Code's auto mode, so it runs the job to the end without waiting for you to approve its steps
on claude.ai.

The first job also adds `.claude/` to the investigation's repository (the setup script and the
instructions the cloud session follows). The branches the sessions push stay on GitHub until you
delete them there.

### Claude Code in your own terminal, or Claude Desktop

The panel's notebook tools are `chembook3d mcp`, an MCP server that talks to the running app on
this computer. Claude Code in your own terminal, or Claude Desktop, can use them too, to read and
change the investigation open in the app. It uses your Claude subscription; no API key is needed.

After `uv run chembook3d` has run once, the command is in the project's `.venv`. Add it to
Claude Code once, with the full path of your Chembook3D folder.

Windows (PowerShell):

```powershell
claude mcp add --scope user chembook3d C:\path\to\Chembook3D\.venv\Scripts\chembook3d.exe mcp
```

Linux and WSL:

```sh
claude mcp add --scope user chembook3d /path/to/Chembook3D/.venv/bin/chembook3d mcp
```

In WSL, add it in the WSL Claude Code, where the app runs. For Claude Desktop (Windows), add
this to its `claude_desktop_config.json` (Settings → Developer → Edit Config) and restart it:

```json
{
  "mcpServers": {
    "chembook3d": {
      "command": "C:\\path\\to\\Chembook3D\\.venv\\Scripts\\chembook3d.exe",
      "args": ["mcp"]
    }
  }
}
```

Start the app and open an investigation first; otherwise Claude's tools say the app is not
running. If the app runs on another port, add `--url http://127.0.0.1:<port>` after `mcp`
(in the JSON, as two more entries in `args`).

## When something goes wrong

What the app says, and what to do about it.

**Starting and updating**

- **The shortcut started the old version.** The start page says why it did not update (git not
  found, not a git checkout, not on `main`, local changes, no network, or `git pull` failed). It
  updates only a checkout on `main` with no local changes; otherwise it starts the version you
  have.
- **"The interface could not be built"**, **"could not be rebuilt"**, **"did not start in
  time"** or **"stopped while starting"**: the details are in `launcher.log` in the app's config
  folder (`%LOCALAPPDATA%\chembook3d` on Windows, `~/.config/chembook3d` on Linux and WSL). In
  WSL, a build that fails with "UNC paths are not supported" ran the Windows Node.js: install
  Node.js inside WSL (see the README's [WSL](../README.md#wsl) setup).
- **The shortcut stopped working**, after moving the checkout or reinstalling uv, Python or
  Node.js: run `uv run chembook3d shortcut` again from the checkout.
- **The app stopped by itself.** Started from the shortcut, it stops about 10 seconds after the
  last Chembook3D tab closes, after 5 minutes without a tab, or while a browser keeps a tab asleep
  for long. Start it again with the shortcut.
- **No browser tab opened** (usual in WSL): open http://127.0.0.1:8765 yourself.
- **The page looks old after a `git pull` by hand**: rebuild the interface with
  `uv run python scripts/build_frontend.py` and start the app again.
- **An older investigation was upgraded.** Opening it backed up its database in its `backups`
  folder before the upgrade.

**Saga and other servers**

- **"… refused the login"**: check the password and the one-time code, then log in again. The
  app never tries again by itself, since Sigma2 blocks addresses that keep failing.
- **"The host key of … is not the one trusted before"**: the server may have been reinstalled,
  or someone may be in the middle of the connection. Check the key with the server's
  administrators; the app will not connect until the old key is removed from `known_hosts`.
- **Something new is missing after an update**: log out of Saga in the app and in again, so the
  background connection picks up the new version. When the update says the helper's SHA-256
  changed, reinstall the helper ([how](#install-or-update-the-saga-helper)); a message that the
  running keeper expects another helper SHA-256 means the installed helper and your checkout
  differ.
- **"The input builder … changed since it was enrolled"**: enroll it again with
  `enroll-builder` ([how](#your-own-input-builder-for-claudes-saga-jobs)).
- **A Saga submission is past the budget**: the refusal shows what is spent and left and the
  `set-budget` command that renews it.
- **X11 windows do not open**: start Xming, then press **New shell** in the Saga tab; the tab
  says when no X server answers.

**Claude**

- **The panel says Claude Code is not installed**: install it, then run `claude` once in a
  terminal to sign in ([how](#claude-in-the-app)); in WSL, inside WSL.
- **Claude says the local tools are not installed**: install them in Settings → **Local
  calculations**. Claude cannot install them.
- **A cloud session's push was refused**: install the [Claude GitHub App](https://github.com/apps/claude)
  on the investigation's repository, then ask Claude to tell the session to push again; its
  results wait there.
