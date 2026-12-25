---
name: using-chembook
description: "How to do things in the Chembook3D app: the canvas, outline and inspector, nodes, edges, steps, branches and groups, energy profiles and the table, analyses (energetic span, selectivity, buried volume), the 3D view and step movie, and playgrounds (make, merge, undo a merge). Use when the person asks how to do something in the app, or where a button is."
---

<!-- Written by scripts/make_skills.py from the docs; do not edit. -->

The text below is Chembook3D's own documentation (README and user guide), copied by
`scripts/make_skills.py`. It is written to the person: "you" is the person, and "Claude" is you.
Answer from it, in a few sentences, with its exact button names, menu paths and commands; never
add a step it does not have. Give the link to the section you used. If it does not answer the
question, say so and point to the [user guide](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md).

You can do much of this for the person with the notebook tools; when they ask how to do it themselves, answer from this text.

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
[matched to a node](https://github.com/jonas-ekeli/Chembook3D/blob/main/README.md#from-output-file-to-energy). A whole folder is imported with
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
[Build a mechanism from a paper](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md#build-a-mechanism-from-a-paper)). Opening one shows the paper's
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
[Join scans](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md#join-scans)). **Scan path…** on two nodes joined by a transition runs on this computer, by a
fixed recipe with GFN2-xTB, g-xTB or MACE-OMOL-0 (see
[Calculations on this computer](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md#calculations-on-this-computer)).

**Inspect** reads an output file without importing it: the job steps, the optimization with its
energy and convergence criteria, and the normal modes. It is offered in the import dialog's file
browser, in the HPC tab and for local jobs.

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
