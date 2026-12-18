---
name: connect-to-hpc
description: "Connecting Chembook3D to Saga or another SSH cluster (HPC): logging in with the password and one-time code, the host key, staying logged in, adding a cluster, importing and sending files, X11 windows, Inspect, joining scans, and letting Claude read or write files there. Use when the person asks how to connect to Saga or an HPC, or how to work with files on it."
---

<!-- Written by scripts/make_skills.py from the docs; do not edit. -->

The text below is Chembook3D's own documentation (README and user guide), copied by
`scripts/make_skills.py`. It is written to the person: "you" is the person, and "Claude" is you.
Answer from it, in a few sentences, with its exact button names, menu paths and commands; never
add a step it does not have. Give the link to the section you used. If it does not answer the
question, say so and point to the [user guide](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md).

You cannot log in to a server or type in its terminal: the person logs in in the HPC tab. Setting up Claude's own Saga jobs is the `saga-helper` skill.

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
([how](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md#install-or-update-the-saga-helper)), then log out of Saga and restart the app.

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
again on Saga after the update that added it ([how](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md#install-or-update-the-saga-helper)).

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
