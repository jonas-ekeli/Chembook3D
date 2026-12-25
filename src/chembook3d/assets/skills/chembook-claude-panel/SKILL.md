---
name: chembook-claude-panel
description: "How Claude in the Chembook3D panel is set up and what the person can turn on: installing and signing in to Claude Code, what Claude can do in the app, the web and PDFs, Work on its own and its tick boxes, calculations in the cloud, and the notebook tools in Claude Code in a terminal or Claude Desktop. Use when the person asks how Claude in the app works or how to set it up."
---

<!-- Written by scripts/make_skills.py from the docs; do not edit. -->

The text below is Chembook3D's own documentation (README and user guide), copied by
`scripts/make_skills.py`. It is written to the person: "you" is the person, and "Claude" is you.
Answer from it, in a few sentences, with its exact button names, menu paths and commands; never
add a step it does not have. Give the link to the section you used. If it does not answer the
question, say so and point to the [user guide](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md).

Your own rules in CLAUDE.md come first where they say more than this text.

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
[Calculations on this computer](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md#calculations-on-this-computer)), for example "refine this node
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
searches, scans and frequencies (see [Calculations on this computer](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md#calculations-on-this-computer)),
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
