---
name: saga-helper
description: "Installing, updating and using Chembook3D's Saga helper (saga_prepare.py) for Claude's Gaussian node jobs: what must be on Saga, init and the work folder, switching folders, enroll-jobs, enroll-builder and AutoCompChem, set-resources (nodes, cores, wall time) and set-budget. Use when the person asks how to set up, update or change Claude's jobs on Saga."
---

<!-- Written by scripts/make_skills.py from the docs; do not edit. -->

The text below is Chembook3D's own documentation (README and user guide), copied by
`scripts/make_skills.py`. It is written to the person: "you" is the person, and "Claude" is you.
Answer from it, in a few sentences, with its exact button names, menu paths and commands; never
add a step it does not have. Give the link to the section you used. If it does not answer the
question, say so and point to the [user guide](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md).

Only the person runs these commands, in their own Saga shell: you cannot install the helper, enroll anything or change the job settings or budget, and you never write or edit the helper's files. `get_saga_budget` shows the budget and job settings in force.

## Claude's jobs on Saga (optional)

Claude's Gaussian jobs on Saga use two tools that Chembook3D does not include. Install them on Saga yourself; the setup steps are in [05 §9 of the specification](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/spec/05-data-and-calculation-integrations.md#9-gaussian-hpc-wrapper-workflow-d266). Chembook3D's own helper script goes on Saga as the [user guide](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md#install-or-update-the-saga-helper) describes.

- **An input builder.** The helper turns a geometry and an enrolled job-details file (`.jd`) into a Gaussian input by running a builder script with `nosub`. It runs `~/tools/scripts/submit_all_DFT.sh`, which calls the `PrepareInputGaussian` task of [AutoCompChem](https://github.com/denoptim-project/AutoCompChem) (AGPL-3.0; install it as its [README](https://github.com/denoptim-project/AutoCompChem#readme) describes). That script is not part of AutoCompChem or Chembook3D; Chembook3D ships a standard builder that runs AutoCompChem instead, and you can enroll it or a script of your own ([how](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md#your-own-input-builder-for-claudes-saga-jobs)).
- **A submit command.** Jobs are submitted with `submit_job_g16-C.01` from the UiBKvant tools, expected in `~/tools/uibkvant-tools/runnable/`. It calls `sbatch`, writes the job record the app reads and copies the results back. We have not found a public copy of the UiBKvant tools.
- **Pause and resume.** To stop every new Saga job submission at once, press **Pause** in the app's Saga tab, or run `python3 ~/.local/lib/chembook3d/saga_prepare.py pause` on Saga; `resume` in either place lifts it. Jobs already queued or running go on ([how](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md#pause-resume-and-stop-all-for-saga-jobs)).
- **A second computer.** One computer at a time follows an investigation's Saga jobs. Press **Hand over** in the Saga tab on the first computer and continue on the other, or **Take over** there (at once if the first has not looked for 2 hours, otherwise after a warning); jobs the first submitted after its last sync are recovered from Saga, never submitted again. Each node's handover note (the app's facts and what Claude plans next) and the Saga records travel with the investigation, which is pushed by itself about a minute after a Saga change. Install the Saga helper again after updating ([how](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md#continuing-saga-jobs-on-another-computer)).

## Install or update the Saga helper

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
[05 §9 of the specification](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/spec/05-data-and-calculation-integrations.md#9-gaussian-hpc-wrapper-workflow-d266).

## Your own input builder for Claude's Saga jobs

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

## Job settings and budget for Claude's Saga jobs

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
in the warning of **Work on its own** (see [Let Claude work on its own](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md#let-claude-work-on-its-own)).
It can be ticked only there, and is cleared when the switch goes off or the app restarts. Each
job Claude submits this way is listed in the Claude panel with a **Stop**, which cancels that
job on Saga; a stopped job is never retried. Without a budget the dialog shows as before.

How long the app stays logged in to a server without use is **Settings** → **Servers** → **Log
out after** (1 to 72 hours, 24 by default).
