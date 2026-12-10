---
name: chembook-setup-and-sharing
description: "Installing, starting, updating and stopping Chembook3D itself (Git, uv, Node.js, Windows, Linux, WSL, the desktop shortcut and launcher, demo investigations), syncing investigations between computers through GitHub, and the read-only HTML copy. Use when the person asks how to install, start, update or share the app or an investigation."
---

<!-- Written by scripts/make_skills.py from the docs; do not edit. -->

The text below is Chembook3D's own documentation (README and user guide), copied by
`scripts/make_skills.py`. It is written to the person: "you" is the person, and "Claude" is you.
Answer from it, in a few sentences, with its exact button names, menu paths and commands; never
add a step it does not have. Give the link to the section you used. If it does not answer the
question, say so and point to the [user guide](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md).

You cannot run commands, install anything, sync or shut the app down: give the person the commands and steps to do themselves.

## Install the tools

You need [Git](https://git-scm.com/), [uv](https://docs.astral.sh/uv/) (it installs Python for you) and [Node.js](https://nodejs.org/) 24 or newer. Node.js is only used to build the interface.

Pick one of the three setups below. On a Windows PC, native Windows is the simplest; WSL works too, but everything, Node.js included, must then be installed inside WSL.

### Windows (PowerShell)

```powershell
winget install --id Git.Git -e
winget install --id astral-sh.uv -e
winget install --id OpenJS.NodeJS.LTS -e
```

Close PowerShell and open a new one so it finds the new commands.

### Linux

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.3/install.sh | bash
```

Open a new terminal, then `nvm install 24`. Git usually comes with the distribution (`sudo apt install git` on Ubuntu).

### WSL

Use the Linux commands above inside WSL. WSL also sees the Windows programs, so without a Node.js inside WSL the Windows `npm` runs instead, and the build fails with "UNC paths are not supported". After installing, check in a new terminal that both commands print paths that do not start with `/mnt/`:

```sh
which node npm
```

Keep the checkout, and your investigation folders, in your WSL home (for example `~/Chembook3D`), not under `/mnt/c`: files there are slow to reach from WSL, and the investigation database may not lock reliably.

## Run it

The same commands work in PowerShell, Linux and WSL. Get the code once:

```sh
git clone https://github.com/jonas-ekeli/Chembook3D.git
cd Chembook3D
```

Build the interface (again after each `git pull` that changes `frontend/`), then start the app:

```sh
uv run python scripts/build_frontend.py
uv run chembook3d
```

This starts the local server on http://127.0.0.1:8765 and opens it in your browser. If no tab opens (usually the case in WSL), open that address yourself in a Windows or Linux browser. Stop the server with Ctrl+C, or with **Shut down** in the app.

### Start it without a terminal

Create a Chembook3D shortcut once, from the folder of your checkout:

```sh
uv run chembook3d shortcut
```

On Windows it goes on the desktop and in the Start menu, on Linux in the app menu, and in WSL on the Windows desktop and Start menu (it starts the app inside WSL). A double-click then:

1. opens a browser tab that shows what it is doing;
2. updates the checkout with `git pull`, but only when it is on `main` with no local changes (otherwise it starts the version you have, and the app says why it was not updated);
3. rebuilds the interface only when `frontend/` changed since the last build, and installs new Python packages if the update asks for them;
4. starts the server in the background, with no terminal window, and the tab turns into the app.

If Chembook3D is already running, the shortcut only opens a tab. Started this way, the server stops by itself about 10 seconds after you close the last Chembook3D tab (a reload is fine), or after 5 minutes without any tab; **Shut down Chembook3D** in the investigation menu (the
investigation's name in the top bar), or **Shut down** on the start screen, stops it at once. What the launcher did is in `launcher.log` in the app's config folder (`%LOCALAPPDATA%\chembook3d` on Windows, `~/.config/chembook3d` on Linux and WSL). If your browser puts background tabs to sleep for a long time, the server may stop while a tab is asleep; start it again with the shortcut.

Run `uv run chembook3d shortcut` again if the shortcut stops working, for example after moving the checkout or reinstalling uv, Python or Node.js.

To try it with some data, create a demo investigation and open that folder from the start screen:

```sh
uv run python scripts/make_demo.py demo-investigation
```

For a real catalytic cycle, `scripts/make_showcase_demo.py` builds one from published calculations: olefin metathesis with the Ru catalysts H2IMes and C1Ph (a CAAC) from Occhipinti et al., *Chem. Sci.* 2022, 13, 5107, deposited in ioChem-BD ([doi:10.19061/iochem-bd-6-113](https://doi.org/10.19061/iochem-bd-6-113)) under CC BY 4.0. It downloads about 40 MB once, checks every file against `scripts/showcase_manifest.json`, and builds both branches with rotamer groups, ethylene joining and leaving, the closed cycle, energy profiles, the energetic span, two selectivities, a rotamer equilibrium, steric maps and notes:

```sh
uv run python scripts/make_showcase_demo.py showcase-investigation
```

Add `--copy showcase.html` to also write its read-only copy, once the interface is built.

Then import an output file with **Import…** at the top of the outline (or drop it on the canvas). To import a whole folder of results at once, browse to it in that dialog and press **Import this folder…**: every output gets a proposed node (by geometry, by a planned node's guess or by file name), which you can check and change before anything is written. Sample outputs are in `tests/fixtures/`. In WSL, the folder and file pickers show the WSL file system; Windows drives are under `/mnt/c`, `/mnt/d` and so on.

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
