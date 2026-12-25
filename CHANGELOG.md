# Changelog

Chembook3D has no released version yet. Version tags (`v*`) start the release build
(`.github/workflows/release.yml`), which keeps a wheel and a source archive as workflow
artifacts and publishes nothing.

## Unreleased

- Merging a playground no longer loses reported energies (A250). When both sides had changed a
  node's values from papers, taking the playground's version removed a second paper's values that
  only the original had. Each value is now its own line in the review, and only one that both sides
  changed is a conflict. The review also shows names of steps, branches, groups and canvases
  instead of ids, and says when only a note differs. Merging a paper's node into your own no longer
  tags yours "from a paper", and a reported value that such a merge does not take is named. A
  paper's structure no longer stands for a group that holds nodes of yours when Claude looks for
  gaps. Pull and restart.
- The energy on **+ Next**, **+ Before**, **Continue with** and **Start before** is now the one the
  profile shows after the click (A247). In a catalytic cycle a button could be off by the whole
  reaction energy. Buttons of a pathway whose arrow was deleted are removed, and building stays on
  when Claude changes a saved profile. Pull and restart.
- A group member with no step of its own now counts in its group's step: step counts, the "No step"
  filter, the command palette, the panels and pathways no longer treat it as having none, and
  members that leave a group, or whose group is dissolved, keep its step (D348). Pull and restart.
- Finding gaps no longer mixes a paper's mechanism with your own (D347). Nodes made from a paper, with
  nothing computed on them, are left out when Claude looks for missing steps and partners, and the
  answer says so. A mechanism split over boxes is followed as one, and side paths with the same
  steps stay apart.
- Gap finding matches structures more strictly (A249). Charge and multiplicity count for IRC ends too,
  every conformer of a group is compared, and the optimized end of an IRC decides over the path's
  last point. Claude is asked only for the edges a transition state lacks, never lowers an edge you
  accepted, never marks a node of yours as a guess, and does not make an IRC end a node twice. The
  search is also several times faster on large molecules. Pull and restart.
- Coordinates read from a paper say when they may be wrong or incomplete (D346). A set broken by an
  unreadable line, a page or a column is doubted on both sides, and so are gaps in the printed atom
  numbers, a number above it that is not its atom count, coordinates in bohr and elements guessed
  from PDB atom names. Titles such as TS1 and TS2 at the tops of pages are no longer taken for
  page headers, which could join two structures into one. Minus signs that a PDF holds as another
  character or apart from their number are read, there and when a reported energy is looked for on
  its page, and changing only the note of a reported value no longer marks it as checked by you.
  Nodes made before are unchanged: ask Claude to list the file's sets again if in doubt. Pull and
  restart.
- Saga jobs are kept track of in five cases where they could be lost or mistaken (D345). A second
  try at a minimum that became another structure no longer replaces a first one with the right
  bonds, and nothing replaces a geometry that an IRC on the node was run from. A job that Slurm
  starts again after a node failure stays in the budget and in the count of jobs at once. When the
  reply to a submission is lost, Claude is told to ask again in a few minutes instead of giving the
  job up, and when only the receipt could not be written, for example because the disk is full, the
  answer names the Slurm job instead of saying that nothing was submitted. Pull, install the Saga
  helper again, log out of the servers, and restart.
- Comparing structures no longer says that a small molecule exchanged hydrogens when it bound (A246).
  Its atoms were paired by position, so an ethylene could seem to swap hydrogens between its two
  carbons, and a sum of species was doubted for how far apart its parts lie. When Claude records a
  paper's energies it is also told which numbers were read off a figure and never looked for by the
  app. Pull and restart.
- A pathway can be built on the canvas (D344). **Build** on a pathway in the drawer, already
  pressed for one started from a node, marks its nodes and arrows and puts **+ Next** (or
  **+ Before**) on the nodes it can go on to. The **Continue with** and **Start before** buttons
  show each node's relative energy and **‡** for a transition state, and light the node on the
  canvas when pointed at. Pull and restart.
- A node can keep the energies a paper reports for it (D343), apart from everything computed: no
  profile, population or warning reads them. Claude records them with the citation, level, zero,
  printed number, page and place; the app looks for each number in the text of the page named
  and marks one it does not find, one read from a figure and one that could not be read. Claude
  can set them beside your own relative energies at one level, without ever subtracting the two.
  Only relative energies are kept. A card and the node's panel show them as the paper's, where
  you can correct or remove them, and **Analyses → Reported by papers** puts them in a table beside
  your own, with CSV export. Opening an investigation updates its database after backing it up.
- "Build mechanism from a paper…" (D343, FR-PANEL-17), in the Claude panel's menu, the command
  palette and on the start page: it asks for the paper, its supporting information and which part
  to build, makes a playground, turns on Work on its own and starts Claude with
  `/build-from-paper` typed in. Pull and restart.
- Claude can make nodes of the coordinates printed in a paper or its supporting information
  (D343). The app finds every coordinate set in a PDF, XYZ or text file, with its page, the
  lines above it and any doubt (atoms missing, atoms on top of each other, a lone atom far off),
  and reads the coordinates straight from the file into planned nodes that say where they come
  from, so Claude never copies a number. Word files must be saved as PDF first. Pull and
  restart.
- The showcase demo named its CAAC catalyst C1Ph, but the published files it is built from are the
  paper's C2Me; its labels now say C2Me. The structures and energies were right and are unchanged.
  A demo built before keeps the old labels: build it again in a new folder (nothing is
  downloaded twice).
- The app says when a Saga minimum became another structure (D342). It compares the bonds with the
  geometry the work started from and names those that formed or broke, with both lengths, in the
  check, the calculation's notes and what Claude is told; Claude then compares it with the nodes
  beside it instead of preparing its single point right away. It is a notice: a minimum is verified
  as before. A submission refused for the budget no longer speaks of reconnecting, a transition
  state no longer warns about the geometry of its own constrained pre-optimization's frequency job,
  and Claude need not name cores and hours for a transition-state job on Saga. Pull, log out of the
  servers, and restart.
- Saga results that belong on a node now get there (D336). The retry of a transition-state or
  minimum job imports like the job it retries. When a minimum slipped into another structure,
  the second try takes over the node's geometry, the first one's calculations stay beside it, and
  undoing the import brings the first geometry back. So does a second transition-state job after
  one with a wrong or a second imaginary mode; a verified transition state is never replaced. An output that is not copied back completely
  is no longer imported in part: the app looks again. Pull, rebuild and restart.
- Claude finds a missing transition state between two minima that nothing joins yet (D334): by
  structure, each the other's nearest conformer and one bond change apart. Before, it only looked
  between minima an edge joined already. Steps that need no transition state, such as an olefin
  binding to the metal or a chelate opening, are no longer listed as gaps (D335), so the real gaps
  come first. For a group, the conformer that was followed or lies nearest is used (A237), and
  the gap names it. A minimum found by following a transition state's mode is no longer refused
  because some other transition state lies near it (A238). An end of an IRC that your files
  optimized becomes a node of that result, with a high-confidence edge, instead of a refined guess
  (A240). When one end of a mode-follow only resembles the minimum its other end is, Claude now
  sees a missing conformer there and makes it a node (A241). Pull and restart.
- Archiving no longer drops a file you ticked (D331). When the first job of a folder was left out,
  the other files ticked in that folder, and a checkpoint shared with another job, were left out
  with it without a word. They now go with the next job, and a ticked file that cannot go is named
  in a warning. Merging two nodes that are in one conformer equilibrium keeps the kept node's
  count, and merging two in different outcomes of one selectivity warns and keeps the kept node's
  outcome, instead of making the selectivity unusable. Undoing a playground's merge says so when a
  free species was taken off an edge since. Pull, rebuild and restart.
- Small fixes for everyday use (D330). Settings say when a save failed or a number was changed to
  fit, and the field shows what is stored. Dragging in a colour picker is one change in the
  history, not dozens. History has "Show older" beyond the newest 200 changes. Deleting a node
  lists its notes too and says plainly that it cannot be undone. Enter and Space select a card or
  arrow reached with the keyboard. The table, profile and canvas exports are in the command
  palette, and the table's file is named after the investigation and the profile. Pull, rebuild
  and restart.
- Dialogs work with the keyboard and say what went wrong (D330). A dialog takes the focus when it
  opens, Tab stays in it, and closing it brings you back to where you were; a question that
  deletes something starts on Cancel. When a deletion is refused, the reason stands in that
  dialog instead of behind it, and a double click no longer sends it twice. Pull, rebuild and
  restart.
- Drawing a change near a C=C with E or Z no longer crashes the app: F on the carbon beside the
  double bond of hex-2-ene ended it at once. A conformer equilibrium with a very high barrier or
  conformer, or at a very low temperature, gives its populations with a note instead of an error,
  and gives no verdict against the next step while part of it is too slow to resolve. A barrier of
  0 shows as 0. An IRC of other atoms than its TS opens with a warning, a measurement with an atom
  that is not there or through two atoms in one place has no value, building from a bare RuCl2
  SMILES works, and a scan can drive the angles 1-2-3 and 1-3-2 together. Pull, rebuild and
  restart.
- Importing an output is easier (D326). A new node goes to a free spot and the canvas moves to it,
  instead of onto the last imported one. The preview has "Import onto", to attach the file to a
  node you already have, such as an xTB frequency job that prints no coordinates. When Import is
  greyed out, the reason stands beside it. "Replace the node's geometry" is no longer offered for
  a file of another molecule, which left the old molecule's calculations on the node. Outputs with
  very long names can be imported. Enter works in the file browser's path, an empty folder says
  so, and New investigation keeps your folder and name when it cannot be made there. Pull, rebuild
  and restart.

- Clearer errors and stricter Claude tools (D329). A tool Claude calls with a misspelt argument is
  now refused with the right name; before, it reported success and changed nothing. Opening an
  investigation whose database is damaged says so and names the newest backup and how to put it
  back, a folder that cannot be made or read gives the reason, and a folder must be given by its
  whole path. Coordinates with nan or inf, as in the output of a failed job, and impossible
  settings are refused instead of breaking the energies later. Pull, rebuild and restart.
- Levels of theory are named by what was computed, also in investigations you already have (D327).
  Gaussian solvents with a comma were cut, so 1,4-dioxane and 1,2-dichloroethane were one level;
  a generic solvent now shows its dielectric constant. ORCA's ZORA, DKH and X2C are part of the
  level. A TD-DFT optimization has the excited state's energy, at a level such as TD-B3LYP, instead
  of the ground state's. When you open an investigation its stored levels are read again once, after
  a backup, and one history entry lists what changed; levels you set by hand stay. Some energies
  that looked comparable then no longer are, and a saved analysis may ask for its level again.
- A single atom, such as chloride, now has G_qh, so profiles it balances are no longer n/a. The same
  TS imported twice counts once in the Curtin–Hammett check. A turnover's δE, TDTS and TDI are the
  pair with the largest energetic span. A file with only a frequency job and two or more imaginary
  frequencies suggests no role (D328). Pull, rebuild and restart.

- Vibrations now move the right way, and several outputs are read more carefully (D325). For
  Gaussian jobs run without NoSymm, the arrows and the animation of a vibration pointed in
  another direction than the molecule on screen; they are turned onto it, also for files you
  imported earlier (once, when you open the investigation, after a backup). No energy or
  frequency changes. A minimum with two or more imaginary frequencies is now warned about, as one
  with a single one was. A frequency of exactly 0 cm⁻¹ no longer stops every energy of the
  investigation: only that G_qh is n/a, with the reason. The G of an IRC end point run at another
  pressure than 1 atm is n/a, as on a node. An output cut off inside a number is refused with a
  clear message. Pull, rebuild and restart.

- Your edits no longer fail while a large import or its preview runs (D324): they wait for it and
  are then saved, and the canvas can be read meanwhile. The same import, undo, merge or delete
  sent twice at once, by a double click, two tabs or Claude, now acts once instead of making two
  nodes. The app's settings (recent list, theme, units) can no longer be reset by two requests
  at the same time or a crash; a damaged settings file is kept as settings.json.unreadable. The
  canvas, the overview and the energies load in about half the time on Python 3.11 and 3.12, and
  previewing a folder import is faster. Pull, rebuild and restart.

- Dragging cards is much faster, and the closed energy drawer no longer slows the app down.
  A card dropped while the canvas was being refreshed no longer jumps back. In the drawer,
  "Continue with" answered after you switched profiles no longer overwrites the other profile's
  pathway, a duplicated profile has its "Continue with" buttons, and a pathway started while the
  profiles load no longer makes an extra "Profile 1". Pull, rebuild and restart.

- Text you type is no longer lost, and windows stay with their investigation (D323). Notes and xyz
  text not saved yet are still there after you select another node, reload the page or Claude
  opens a playground, and the editor says so when the saved text changed meanwhile. A Merge,
  Archive or other window open when the investigation switches now closes; before, Merge could
  merge the same nodes in the playground just opened. Renaming a node and clicking another one no
  longer jumps back to the first, two tags added quickly are both kept, Claude's questions show
  over any open window, and Escape closes only the top window. Pull, rebuild and restart.

- Merging and undoing no longer lose records (D321). Merging a playground in which you had merged
  two nodes could drop the merged node's calculations, edges and notes when you ticked its
  removal; the removal now brings the changes that moved them, and a merge that would still lose
  a record is refused, naming it. Undo merge of two nodes works again when the merged node was a
  group's representative, a box's face, a branch's split point or had a scan path on its edge,
  also for merges you made earlier, and the merge now keeps every scan path of a dropped edge.
  Undo import lists the energy profiles, equilibria, boxes and branches that name a node it
  deletes. Pull, rebuild and restart.

- Merging a playground now carries its Saga jobs over to the original (D311, your ask): every
  job of a node that is in the original after the merge moves there with its records, running
  or ended, so the original's watcher follows it and Claude can make the TS child, single point
  or retry there. The merge window lists each job and whether it moves as you tick, and warns
  for a running job that stays because its node is not merged. Work on its own stays off: the
  result says how many jobs are now followed, so you turn it on to continue them. Undo merge
  moves them back. Make its own investigation… takes the playground's Saga jobs along to its new
  folder, and Discard waits while one of them is still submitted, queued or running, naming each.
  Pull, rebuild and restart; no Saga helper reinstall.

- The node panel's list of calculations now marks the one the node's geometry comes from with a
  "Node geometry" tag, and inside any other calculation with the node's atoms a button "Use as
  node geometry" makes its final structure the node's, for when the automatic choice picked the
  wrong one (D308, your ask). The node's geometry level and energies follow it, no derived node
  is made, and the change is in the node's history. Claude has the same as the tool
  `use_calculation_geometry`. The details are A224, awaiting your confirmation.

- Claude can now ask to start a TS optimization on Saga from a structure it chose, when there is
  no finished constrained parent or scan (D303, your ask). The dialog shows where the structure
  came from and the bonds that should change, with their lengths; the job counts as one of the
  node's two TS children. This is part 3 of 3. Install the Saga helper again (its SHA-256
  changed), then log out of Saga and restart the app (keeper protocol 18). The details are A219,
  awaiting your confirmation.

- Claude can now ask, with a reason, for a TS child from the top of a relaxed Saga scan that
  still runs (D303, your ask). You confirm it in a dialog, "Allow an exception to the Saga job
  order?", which says the rule set aside and what the job will do; "Work on its own" never
  approves it. The scan keeps running: the helper copies its output into a snapshot and the top
  comes from that. Claude can also read how far a running node job has got, and the watcher
  shows it. This is part 1 of 3 (stopping a job to use what it has done, and a TS from a chosen
  structure, follow). Pull and restart the app, install the Saga helper again, run
  `python3 ~/.local/lib/chembook3d/saga_prepare.py enroll-scratch PATH` once in your own Saga
  shell, then log out of Saga, close the app and start it again so the keeper restarts. The
  details are A217, awaiting your confirmation.
- Claude can now ask to stop one of its running Saga node jobs to use what it has done (D303,
  your ask). The dialog says why; for a running scan you pick one of two ways, keeping it
  running (a snapshot, both jobs charged) or stopping it and using the salvaged output. A
  salvaged job is not retried and the node goes on; your own Stop still stops the node. This is
  part 2 of 3. Install the Saga helper again (its SHA-256 changed), then log out of Saga, close
  the app and start it again (keeper protocol 17). The details are A218, awaiting your
  confirmation.

- Claude can now freeze up to four bonds, angles or dihedrals in a Saga pre-optimization, so a
  concerted TS with two forming bonds is held properly (D302, your ask). Before, only one
  distance could be frozen. A mode counts as a TS guess when it moves at least one frozen bond
  as the TS needs, and the review shows every frozen coordinate with its value. Older attempts
  still show their one frozen pair. Your own test jobs keep one pair. Pull and restart the app,
  install the Saga helper again, then log out of Saga, close the app and start it again so the
  keeper restarts. The details are A215, awaiting your confirmation.

- Claude's help skills now also explain how values are computed and checked (why a G is n/a,
  what a warning means, what the app supports), what to do when something goes wrong, and every
  setting (D295, your ask). The user guide gains the sections "Settings" and "When something
  goes wrong" they come from. Pull and restart the app.

- Claude in the panel answers questions about the app from the docs (D294, your ask). Six help
  skills, loaded only when a question needs them: using the app, installing and sharing it,
  installing local methods (MACE, xTB, local DFT), connecting to Saga, the Saga helper, and the
  Claude panel itself. Their text is copied from the README and the user guide, so Claude gives
  the guide's own buttons and commands. The user guide gains a section on the helper's job
  settings and budget (`set-resources`, `set-budget`). Claude still cannot install anything or
  run commands; it tells you the steps. Pull and restart the app. The details are A211,
  awaiting your confirmation.

- Name the Saga work folder as you like and move Claude's node jobs to a new one (D281, your
  pick). Any name of letters, digits, `-` and `_` works, still directly in your project folder;
  `init` now takes only a new, empty folder. `saga_prepare.py init NEW_FOLDER --switch` moves
  node jobs there once none of the current folder's jobs is queued or running: the old folder
  and its results stay as they are, your input builder and job settings stay, and you run
  `enroll-jobs` and `set-budget` again. Import finished node jobs before switching, since the
  app then reads only the new folder. The helper changes: transfer and reinstall
  `saga_prepare.py`, then log out of Saga, close the app and start it again (05 §9). The details
  are A208, awaiting your confirmation.

- Claude knows what to do when a Saga minimum ends as another structure (D280), for example
  a complex that falls into the next intermediate. It optimizes a guess here first (MACE when
  installed), compares the imported minimum with its guess, and calls one whose bonds changed
  slipped, not verified, whatever its frequencies. It then tries once more from the guess moved
  away from the structure it fell into, and if that slips too, runs a relaxed scan of the
  changed coordinate to show whether such a minimum exists at this level, and stops. It never
  holds a coordinate fixed to pass a structure off as a minimum. Instructions only: nothing
  changes on Saga. Restart the Claude panel after pulling.

- Claude can follow a Saga relaxed scan that has no top (D277, part 3 of 3). A scan that
  climbs to its end is continued outward from its last converged point; one that falls after
  a sudden drop is reversed from the first point after the drop, back toward its start. The
  helper reads the point from the scan's output and keeps the coordinate, step size and held
  coordinates; it is the request's second scan, reviewed as any other. A scan stopped at its
  wall time gets the one retry, from its last converged point with the steps it has left.
  Reinstall the Saga helper now (05 §9), then log out of Saga in the app and start it again
  so the keeper restarts.

- Claude can start a TS child from the top of a relaxed scan on Saga (D277, part 2 of 3). The
  helper reads the scan's converged points from its output itself, splits the scan where a
  step falls in energy with an obvious jump in the structure (or where Claude names such a
  step and says why), and takes the highest point between two lower ones. The child runs all
  five steps of your TS job description from there and is checked as any TS child. The review
  shows the scan curve in kcal/mol. When the curve has no top, Claude is told its shape and no
  child is written. The finished TS replaces the node's geometry. The helper and the keeper
  change; reinstall the helper once after the last part (05 §9).

- Claude can run a relaxed scan on Saga for a difficult transition state (D277, part 1 of 3).
  It names the bond, angle or dihedral to scan, the number of steps and the step size, and up
  to two coordinates to hold; the helper writes the ModRedundant lines into your enrolled
  minimum job description itself and drops the frequency step. It refuses more than 10 steps
  and anything outside the limits you agreed (A202), and a node request runs at most 2 scans.
  You review each scan as any node job, with its coordinate, start, end and lines, and the
  app imports the finished scan into the node with no verdict. The TS child from the top of a
  scan and the continuation and reversal come in the next two parts. The Saga helper and the
  keeper change; reinstall the helper once after the last part (05 §9).

- Claude can submit Saga node jobs without asking you each time, within a standing budget you
  set on Saga (D272a–b, the last part of D272). Run `saga_prepare.py set-budget 4 4000` on
  Saga (jobs at once and core-hours, Chembook's own limit, not the project's quota), then tick
  the new *Also submit Saga node jobs without asking* box when you turn on "Work on its own".
  Without a budget every submission still asks. The helper refuses anything past the budget
  and says how to renew it. Each job submitted this way is listed in the Claude panel with a
  Stop, which cancels it on Saga, and a stopped job is never retried. The tick is cleared when
  you turn the switch off. The Saga helper and the keeper change: after pulling, transfer and
  reinstall `saga_prepare.py`, run `set-budget` once, then log out of Saga, close the app and
  start it again (05 §9). The details are A198, awaiting your confirmation.

- The Claude panel now starts Claude Code with only the tools it needs of its own: searching
  the web, opening a page and loading the notebook tools (D276, your pick from the Saga safety
  review). Before, only a few shell and editing tools were blocked by name, so a tool such as
  Monitor, which runs commands, would have asked you in the terminal, and one Yes could have
  given Claude a shell that reads the keeper's token for your Saga login. Now no other tool
  of Claude Code is offered at all, and shell, file and agent tools stay denied in the settings
  as a second layer (A201, awaiting your confirmation). If the panel says Claude Code does not
  know `--tools`, run `claude update`. Restart the Claude panel after pulling.

- While Claude works on its own, it opens web pages without asking only on trusted literature
  sites (D275, your pick from the Saga safety review): DOI links, the main journals, arXiv and
  ChemRxiv, PubMed, the NIST data, the Basis Set Exchange, Wikipedia and the manuals of
  Gaussian, ORCA, xTB and CREST. Any other site asks in the terminal as it does with the switch
  off, so a misleading page or file can no longer have Claude send your results to an unknown
  address. Claude is told to leave such a page and list it in its summary. The list is
  `LITERATURE_SITES` in `claude_panel.py` (A200, awaiting your confirmation; add or remove
  sites there). Restart the Claude panel after pulling.

- A Saga login now lasts 24 hours without use instead of 12 (A69), so it can last through a
  day-long job the app follows. The watcher's own checks still don't count as use. Your
  computer must stay awake and online: a connection that drops still needs a new login with
  your code. After pulling, log out of Saga and restart the app, so the keeper is new.

- A Saga single point can read the verified geometry from its checkpoint (D274, your pick).
  Your SP job description's first step reads `Geom=Check Guess=Read`, which the helper refused
  because nothing was staged beside a single point. The helper now accepts that first step
  with the job description's own basis set, and at submission it stages the verified job's own
  checkpoint beside the input, after checking its digest again. The review names it. The Saga
  helper changes: after pulling, transfer and reinstall `saga_prepare.py`, then log out of Saga
  and restart the app (05 §9). The enrollment stays as it is.

- A Saga TS child now lands at its parent's level of theory. The child reads its basis set from
  the parent's checkpoint, so its output names none, and it showed up as "PBEPBE-GD3-BJ/?".
  The app now gives it the basis set of the parent's import, as it already does for IRC jobs,
  and says so in the calculations' notes (A199, awaiting your confirmation). The child you
  already imported keeps "?": set its level by hand, or remove it and import it again. This is
  in the app only, so pull and restart.

- A Saga TS child for a migration can now be verified (D273, your answer to Q116). The frozen
  bond still has to meet the D269 floor. When the agent names at least two bonds as forming or
  breaking, a further bond only has to change that way, moving at least a 0.1 bond share,
  since a migrating atom moves mostly across the bond it leaves. A further bond named without
  a change still has to meet the floor. This is in the app only: the Saga helper is unchanged,
  so pulling and restarting the app is enough.

- Claude finds the Saga pilot folder by itself. `list_servers` now names the enrolled pilot
  directory and its `geometries` folder, and a file path outside the pilot is refused with
  that directory named, instead of "outside the pilot's approved results directory". The Saga
  helper is unchanged; after pulling, log out of Saga and restart the app so the keeper is new.

- Saga node jobs that end badly are classified, and two kinds get one retry (D272c, third
  part of D272). When a job the app follows ends without importing, the Saga helper reads its
  wrapper log and output and says what ended it: wall-time stop, cancellation, unconverged
  optimization, SCF failure, crash or unknown. After a wall-time stop or an unconverged
  optimization the agent can prepare one retry (`retry_saga_node_job`) with the same job
  description from the job's last point, which the helper reads itself; everything else is
  reported and the node stops. A retry needs **Submit job** as before and does not count
  toward the node request's limits. The marker rule is A197, awaiting your confirmation. The
  Saga helper changes: after pulling, transfer and reinstall `saga_prepare.py`, then log out
  of Saga, close the app and start it again (05 §9). The enrollment stays as it is.

- The app checks the agent's Saga TS children and minima, and the agent can run their single
  points (D272d–f, second part of D272). As a TS child or unconstrained minimum imports, the
  app checks it and writes the verdict and its reason into the calculations' notes: a TS needs
  normal termination, an unconstrained converged optimization and exactly one imaginary mode
  that moves the frozen bond (and any other bond the agent names for the step) enough; a
  minimum needs no imaginary frequency, and with one the agent gets a displaced geometry for
  one more try. A verified TS or minimum can then get its single point
  (`prepare_saga_node_sp`) from your enrolled single-point job description on the geometry in
  its own checkpoint, with **Submit job** as before, at most 2 per node request. While Claude
  waits for Saga jobs, typing in the panel ends the wait so your message reaches it. The Saga
  helper changes: after pulling, transfer and reinstall `saga_prepare.py`, enroll the
  single-point job description as the third name of `enroll-jobs`, then log
  out of Saga, close the app and start it again (05 §9). Before the first live single point,
  run the generator once by hand with `nosub` and compare its input with the preview.

- The app follows the agent's Saga jobs while Claude works on its own (D272g, first part of
  D272). While the app is open and you are logged in to Saga, it looks at each submitted node
  parent or TS child every 30 minutes with status reads only, imports what completed into its
  node, and wakes Claude only when a job ends. While only Saga jobs run, Claude is not woken
  every 45 minutes to hear they still run, so waiting costs no plan usage. When the Saga login
  ends the app pauses until you log in again, and its reads do not keep the login alive. The
  Claude panel says how many jobs it follows and when it looks next. The keeper's protocol
  changes: after pulling, log out of Saga, close the app and start it again so a new keeper
  starts. The Saga helper is unchanged.

- Saga node results come into the notebook (D271, last part): `import_saga_node_result`
  imports a finished parent or TS child into the node as an ordinary calculation, once, after
  the wrapper log shows the job completed. Its notes name the node request, the seed, the
  attempt and Slurm job, the parent attempt and mode, and say the TS is not yet verified. Each
  parent now names its seed (the frame, calculation or guess tool and why), which both reviews
  show.

- A finished Saga node parent can seed the TS (D271, second part): `inspect_preoptimization_modes`
  reads its copied-back results through the pilot's scoped reads, and
  `prepare_ts_from_preoptimization` prepares the unconstrained child from the enrolled project
  TS job description (its steps 4 and 5), staging only the parent's own checkpoint. The helper's
  SHA-256 changes again: reinstall it on Saga and log in again (05 §9).

- The agent can prepare and submit a parent calculation on Saga for a node you name (D271,
  first part): `prepare_saga_node_parent` runs the operator-enrolled project minimum job
  description on an XYZ the agent wrote, with the node's charge and multiplicity checked in
  every generated step and one distance frozen for a TS guess. Each submission is reviewed in
  the app; one node request starts at most 2 parents and 2 TS children. The operator enrolls
  the job descriptions once with the helper's new `enroll-jobs`. The helper's SHA-256
  changes: reinstall it on Saga and log in again from the updated checkout (05 §9).

- The Saga operator can replace the enrolled TS bundle with the next validated one by
  running the helper's `enroll-ts` with `--replace` (D270). Earlier TS attempts stay
  readable by ID through `get_prepared_job`, keep their Slurm receipts and can never be
  prepared or submitted again. The helper's SHA-256 changes: reinstall it on Saga and log
  in again from the updated checkout (05 §9).

- The first live Saga TS replay was followed to completion and verified: the unconstrained
  optimization converged with one imaginary mode along the intended bond (05 §9).

- An imaginary mode of a constrained pre-optimization can be chosen for a TS only when its
  motion lies within 60° of the frozen bond and the stretch is at least a quarter of the
  mode's largest atom motion (D269). Mode inspection reports both numbers.

- Building from a folder, from what the gap-filling validation run showed (A195): `find_gaps`
  orders its holes by usefulness across kinds (an edge alone, certain fills, one TS guess,
  evidence first, choices) instead of kind by kind, keeps each kind's first places in a
  listing, and takes `kind` (with `offset`) to list one kind. A mode-follow end that returned
  to its TS is a failed follow, listed apart under `weak` and never counted as a hole; open
  ends of several TSs on one structure say that one node fills them all and come first. The
  playbook fills the certain holes in order up to the 10, not a sample. A mode-follow end no
  longer "matches another TS" when that TS is the followed one's own output in the folder.

- `chembook3d saga-ts-bundle` accepts archive paths through `..`, mapped or subst drives
  and short Windows names, and reports a cut-off or malformed archive as a message instead
  of a traceback. On Windows, two preparations publishing the same attempt at once no longer
  fail while the other is still being written.

- The Saga helper supports an operator-enrolled TS replay from an archived constrained
  pre-optimization. The app reviews the selected mode, parent job, input, checkpoint and
  allocation before the wrapper can submit. The workstation can create an enrollment
  with `chembook3d saga-ts-bundle`.

- The local HPC pilot can inspect imaginary modes from a constrained pre-optimization
  and prepare a transition-state job using the producing attempt's checkpoint.
  Submission review includes the parent job, selected mode and checkpoint digest.

- In the local HPC pilot, the agent can freeze one distance in a five-step Gaussian
  pre-optimization. The app shows the selected atom pair and revised input for approval.

- Building from a folder, from what validation run 6 showed (A194): two optimizations at one
  level that end on one structure are two runs, kept as two nodes in one conformer group
  (`group_structures` names them in `runs`, the merge preview too, and Claude's own merge of
  them is refused unless `anyway`); each association `find_direct_links` lists carries the edge
  to propose, a grouped end as its group; a conformer search's structure, or a node only at xTB
  or another lower kind of method under a DFT TS, is a weaker match (`other_level`; a
  mode-follow link through one is low). The playbook proposes every association listed and a
  "one side" TS's candidate at low, and no longer asks the person to open a page for Tidy.

- A mirror image is another molecule (D267): no mechanism tool counts a match that turns a
  stereocentre into its mirror image as the same structure or a link (`find_ts_partners`, A184's
  bond check, mode-follow and IRC end matching, `find_direct_links`, `group_structures`, the
  duplicate checks). A TS side or end that fits a node only reflected says "mirror image of …:
  the matching minimum is not in the investigation", `find_gaps` lists it as
  `missing_mirror_image`, and build_structure's new `mirror` step makes it. A doubt only from
  centres with like neighbours (a methyl's hydrogens) no longer holds the bond check back.

- An IRC end's optimization goes into its TS's IRC from the single import too (D268, confirming
  A192): the import dialog and Claude's import tools plan it there, say so, and offer "Make a
  new node instead".

- The Saga pilot can submit one operator-enabled Gaussian minimum after the user
  reviews the input, account and resources in the app. Looking up the same
  attempt recovers its Slurm receipt after a lost reply. The submission workflow
  has been tested with a local scheduler stand-in and a live Saga water calculation
  through optimization, frequency analysis and copy-back (D266, 05 §9).

- On enrolled Saga accounts, the cluster helper now enforces the notebook agent's
  file permissions for listing, reading results, importing and creating new XYZ
  files. Existing enrollments can update the helper in place (D266, 05 §9).

- The notebook agent can reproduce one manually verified Gaussian minimum input through
  an existing Saga login. The operator enrolls the reference on Saga. The helper runs the
  generator with `nosub` and checks the full input against its SHA-256 digest (D266).

- The local HPC pilot can prepare a Gaussian optimization from an approved job description
  and XYZ geometry. The app shows the input and resources for approval and retains the
  attempt so a lost submission reply can be checked without submitting twice (D266).

- Building from a folder, from what validation run 5 showed (A193): `find_direct_links` no
  longer offers a metallacyclobutane as an olefin association (a bond between the species and a
  non-metal atom of the core is a cycloaddition, which has a TS) and lists one line per pair of
  molecules, the nearest conformers with `other_pairs` counting the rest; on the run's playground
  after the import it gave 13 lines where it gave 433. `group_structures` names each member's node
  and marks a TS, and the playbook makes the conformer groups right after the import, before any
  linking, and proposes the direct links rated medium without waiting for a chemistry choice. A
  mode-follow end that matches nothing within 0.5 Å but has the bonds of a node within 1.0 Å is
  taken as another conformer of it (medium), and no node is made from it unless asked anyway;
  a node of no role at a TS's structure (a single point on it) is never an end's match.
- Building from a folder, from what validation run 4 showed (A190–A192): `find_direct_links`
  lists the steps between minima with no TS (a free species joining or leaving, ranked by the
  RMSD of the complex without it; a coordination or conformation change, "no TS: direct
  link?"), naming small molecules imported as nodes that should be free species; on the run's
  playground it listed 15 of the 18 reachable minimum-to-minimum steps of the answer key in about
  10 s. The batch import sends an IRC end's optimization into its TS's IRC (its name and first
  or final structure show it), and such a node is never another TS's partner. A mode-follow
  end over one group's conformers stands for the group, over ungrouped conformers for the
  nearest (medium), and a soft mode's end may match within 1.0 Å (medium). The playbook makes
  small molecules free species, groups conformers, proposes the direct links and rewrites its
  summary note at the end.
- Faster and more reliable building from a folder, from what validation run 3 showed (A187–A189):
  `find_ts_partners` takes several TSs at once (`tss`, or `all_ts` "unlinked"/"all") and answers
  each in a few lines, about a minute for 47 TSs of a real folder where one call took 2–5 minutes
  before (FR-MCP-26); Match atoms stops a TS search at the first match that keeps the bonds off the
  mode, and the bond check matches a pair through the TS, which no longer swaps an olefin's two
  carbons into a false "does not link". Long tool answers keep one value per line, so Claude can
  read a saved answer in parts. Mode-follows start 0.4 Å along the mode and relax for up to 60
  steps (before 0.1 Å and 40, which often sent both ends to one structure); an end is never matched
  to a TS, a scan or constrained geometry or a structure with an imaginary frequency, an end still at
  the TS along the mode "returned to the TS", and a folder's outputs are read once while they do not
  change. A batch import takes an IRC sent to the TS file of the same batch, as its plan shows it, and
  never attaches a minimum's file to a TS node as its duplicate, nor a TS's to a minimum.
- Fixed: while working on its own, Claude stopped after nine of its local jobs had ended, because
  Claude Code ends a turn after its Stop hook has blocked nine times in a row (D231). The panel now
  raises that cap. `/build-mechanism` runs the TS partner search on every TS before it starts any
  mode-follow.
- Claude finds the minima a transition state links starting from the TS (FR-MCP-25, A186):
  `find_ts_partners` predicts from the TS's imaginary mode the bonds that form and break on each
  side, searches the investigation's true minima and free species (and a minimum plus a free species,
  for a species that joins or leaves; never TSs, scan or constrained geometries or structures with an
  imaginary frequency) whatever their atom order, lists those at the TS's geometry level nearest
  first (other levels only when a side has none, marked) and runs the bond check along the mode on
  the best pair. The `/build-mechanism` playbook uses
  it for every TS without an IRC instead of guessing partners, starts mode-follows in batches and
  works through every TS, attaches files that duplicate a node's geometry, and goes on when Tidy
  finds no page open.
- Claude fills gaps in a mechanism it builds from a folder with MACE-OMOL-0 guesses (D265, FR-PANEL-10,
  FR-MCP-24): `find_gaps` lists the holes (a TS with no edge on a side, two minima one step apart with no
  TS, minima more than one step apart, an edge whose atoms do not balance, a cycle that does not give back
  the catalyst), each with its bonds and a suggested fill; `propose_mechanism` takes the hole an edge fills
  (low confidence, "Filled by Claude") and the nodes built for it, which become planned "(MACE guess)"
  nodes holding MACE results only. At most 10 holes a run; the 11th is refused. The start dialog has "Fill
  gaps with MACE guesses", on by default with a 6-hour job limit (A185); unticked, the command gets
  `--no-gaps` and the limit stays 4 hours.
- "Build mechanism from folder…" (D263a, FR-PANEL-09), in the Claude panel's menu, the command palette and
  on the start page (for a new investigation): it asks for the folder of outputs, the longest local job
  (4 hours) and whether to use the literature, shows the Work on its own warning, makes a playground,
  turns the switch on there and starts Claude with `/build-mechanism <folder>` typed in, where it can be
  followed and stopped. The command is the playbook (D263g, h): survey, import, group, link each TS
  cheapest evidence first, propose the edges with their confidence and evidence, tidy and a summary note
  with a review list; it keeps the energy rules, flags what it must not decide, and uses the literature
  only where D263h says (none with `--no-literature`).
- The notebook agent can check a Saga Gaussian job by its Slurm ID, distinguish cancellation
  from normal exit, and report convergence and frequencies from accessible output (D266).
- Edges Claude proposes carry a confidence and evidence until you accept them (D264): in a playground
  `propose_mechanism` writes many edges at once, each high, medium or low (A184) with what settled it,
  and puts nodes in steps and groups. Each open proposal has a badge on its arrow; the edge's panel shows
  the evidence with Accept, Fix… (move one end), Reject and Accept all high; "To review" in the canvas
  bar and the Filters shows only the open proposals and their nodes. The playground's merge review warns
  about proposals still open, without blocking. In a playground, while Claude works on its own, it merges
  two nodes it made itself without asking. Migration 0039.
- A transition state's imaginary mode can be followed on this computer (D263c, A184): its frequency
  calculation's structure, at any level, is pushed 0.1 Å both ways along the mode and each end relaxed
  for up to 40 steps with MACE-OMOL-0 or GFN2-xTB. The result is never imported: the ends are matched
  against the nodes (and a folder's outputs) by their bonds and an RMSD under 0.5 Å, with a verdict
  (links A and B, one end matches, none, or both on one structure), shown in Local jobs. Claude uses
  `start_local_follow_mode`, `get_follow_mode_ends` and `make_node_from_end`, which makes a planned node
  from an end that matches nothing.
- Claude can build a mechanism from a folder of outputs (D263): `survey_folder` reads every output
  in it without importing (per job step the level, energy, G and imaginary frequencies; files ending on
  the same geometry; restarts; what is imported already), `compare_structures` says which bonds form
  and break between two structures whatever their atom order (a side may be a sum of species) and
  whether a TS links two minima along its imaginary mode (A184), and `group_structures` sorts many
  into isomers, conformers and duplicates. The import's duplicate check no longer depends on atom
  order: a duplicate numbered otherwise is attached in the node's numbering.
- A minimum's imaginary mode from a local GFN2-xTB, g-xTB or MACE-OMOL-0 frequency job can be fixed on
  this computer (D261): Fix imaginary mode in the frequency calculation tries the structure pushed both
  ways along the mode, keeps the lower try without an imaginary mode, and offers to replace the
  geometry at that level. Claude starts one with `start_local_fix_mode`.
- An optimization at a level a node already has can replace the node's geometry at that level
  (D260), when picked in the import dialog or in Local jobs and confirmed; a derived node stays the
  default. What it replaces, and what sits on that, is removed (D259).
- One calculation can be removed from its node (D259): Remove… in its record, after a confirm that
  lists the frequency jobs and single points sitting on it, which go with it. Claude asks for it with
  `remove_calculation`.
- A local refine can start from another structure (D258): one of the node's other geometries, pasted XYZ
  text or a built structure, with the node's atoms in its order; the result is imported onto the node
  by the usual rules, so a free species takes a level it lacks beside its geometry.
- Energies are reused between edits (D257): after an edit the energy options and the energy view
  recompute only the nodes the edit touched, instead of every node.
- The canvas no longer reads every scan shown on an edge from its file on each load (D256): with
  more than 32 such scans every load took seconds; each scan is now read once.
- A single point or frequency job now remembers which calculation's geometry it is at (D255), so a
  later optimization or a level override no longer moves it to another geometry: a corrected
  optimization level carries its single points with it, and a geometry level set by hand against
  the coordinates gets a warning. Older investigations are linked once when opened, with no value
  changing.
- Duplicate TSs and conformers are now found at the analysis's level of theory (D254): two nodes
  whose MACE geometries agree count once at MACE//MACE even when their DFT geometries differ. A
  card no longer shows a relative energy across other atoms than the reference's, as profiles
  already did (D221).
- Which geometry a calculation is at is decided by one rule everywhere (D253): the import preview
  now agrees with what is stored and with energies (a node whose optimization ran elsewhere, a
  frequency job whose coordinates match none), and undoing an import is blocked while a later
  single point or frequency job takes its geometry level from it.
- The geometry tolerance (Same geometry) is now kept in each investigation (D252), so a folder
  matches calculations to geometries the same way on every computer; an existing one takes the
  app's current value once when it is opened, and each change is in its history.
- A level override that leaves no calculation at the old level now moves the saved selectivities,
  turnovers and conformer equilibria on it, and the energy view, to the new level, in the
  history (D251); an analysis left at an empty level says so instead of "No G at this level".
- The node panel's imaginary-frequency count is now from the frequency job the shown value
  was checked against, also for E, rather than the node's latest frequency job (D250).
- A free species' warnings (an imaginary frequency, spin contamination, MACE thermochemistry
  and the others) now show wherever its energy is added: profiles, the energy table, edges,
  cards, selectivities and equilibria (D249).
- The database is backed up before a one-off repair runs, also when no upgrade is needed
  (D248); a repair that keeps failing is backed up once.
- Normal modes take about an eighth of the room (D247): they move to a table of their own,
  compressed, with every number kept, and the upgrade shrinks the database file (a real
  investigation: 43 MB to about 15 MB). Sync now warns when a synced file, the database above
  all, reaches 80 MB, before GitHub's 100 MB limit refuses the push (FR-SYNC-10).
- Lower levels beside a node's geometry (D246): a MACE or xTB optimization from a DFT geometry
  is added beside it (the node keeps its geometry), a free species also takes a new level from
  a built structure, and a local single point can be run at any of the node's geometries, so one
  free species holds every level of its molecule. Refine geometry and Single point now open on a
  free species.
- TS guess correction (D239): optionally, the TS guess's forming bond is held at six lengths
  and the frame with the highest PBE-D3M(BJ)/def2-SVP single point becomes a second TS node.
- TS guess on this computer (D238): two structures joined by an edge give a starting structure
  for a TS, found with MACE-OMOL-0 (both ends minimized, an IDPP band, Sella's saddle search and
  a check that the mode is on the reacting atoms), imported as a new TS node between them.
- MACE-OMOL-0 on this computer (D237): an optional install of the machine-learned potential and
  its own environment, after accepting the model's licence; Refine geometry with it keeps the
  pi-complexes and cycloaddition barriers that xTB loses, for guess structures.
- Claude reads PDFs (D232): a paper or its supporting information on this computer, page by
  page, with the pages a compound's label is on and pages or parts of pages as pictures it can
  see; scanned pages are said to have no text.
- Claude checks a structure read from a paper (D233): it draws a SMILES, a build or a node in 2D
  as a picture, with its formula and each metal's bonded atoms.
- Crystal structures (D234): Claude searches the open Crystallography Open Database and reads an
  entry or a CIF as its whole molecules, ready to save as nodes; Inspect opens CIFs.
- Calculations on this computer (D213 to D220): a tools installer and a detached runner; refine
  with GFN2-xTB, optional g-xTB, B97-3c, r2SCAN-3c and an ONIOM core; transition state searches
  with frequencies; relaxed and 2D grid scans shown as an energy surface; a running job can be
  inspected point by point.
- Faster with large investigations: the canvas, node list and overview load in a fixed number of
  queries, the energy view lists each edge once, fewer fetches after each change, and a smoother
  canvas with many cards.
- Notebook ownership: a new investigation is created in one commit, and a late create or open no
  longer takes over an investigation that is open elsewhere.
- Fixes: stale results and pressure safety from an audit, the canvas drawn only once the saved
  view is restored, Shut down from an investigation in one click, and 3D viewers that release
  their page listeners.
- Arrows to sub-investigation stubs meet each end on the facing sides (D212).
- Energy profiles (D221): a branch that closes a cycle and holds groups starts its pathway at its
  first step; a point with other atoms or another charge than the reference shows n/a with the
  reason (W-COMPARE) instead of a value far off the axis; a removed pathway can be put back, a
  pathway is added once, and one that lost a node stays listed.
- Editing a pathway (D228): an arrow into a group takes the group and the pathway goes on; each
  step has a menu to swap it for another conformer or node, branch off a second pathway, start
  or end the pathway there, and move it along the axis; a pathway grows at its start too
  ("Start before"), and can follow an arrow backwards.
- Documentation: a restructured code map, an architecture map, a user guide covering the core of
  the app, and README screenshots in dark mode.
- CI: parallel pytest, time limits and pinned actions; then dependency audits, CodeQL, a
  Python 3.13 backend job, a bundle size budget and a release build.
- Tests: a 500-node stress case timed in pytest and in the browser, axe-core accessibility checks
  (and fixes for what they found on the start page and the app bar), tests for the last two HTTP
  routes no test called, and coverage of the Saga keeper and the local worker processes.
