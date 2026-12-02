---
name: chembook-troubleshooting
description: "What to do when something in Chembook3D goes wrong: the app or shortcut does not start or update, the interface build fails, launcher.log, a refused Saga login or changed host key, Saga features missing after an update, the helper or input builder refused, X11, Claude Code not installed, local tools missing, a refused cloud push. Use when the person reports an error message or something not working."
---

<!-- Written by scripts/make_skills.py from the docs; do not edit. -->

The text below is Chembook3D's own documentation (README and user guide), copied by
`scripts/make_skills.py`. It is written to the person: "you" is the person, and "Claude" is you.
Answer from it, in a few sentences, with its exact button names, menu paths and commands; never
add a step it does not have. Give the link to the section you used. If it does not answer the
question, say so and point to the [user guide](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md).

Quote the message the person sees if they give it. When the text does not cover the problem, say so, and ask for the message or `launcher.log`; never guess a fix.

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
  Node.js inside WSL (see the README's [WSL](https://github.com/jonas-ekeli/Chembook3D/blob/main/README.md#wsl) setup).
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
  changed, reinstall the helper ([how](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md#install-or-update-the-saga-helper)); a message that the
  running keeper expects another helper SHA-256 means the installed helper and your checkout
  differ.
- **"The input builder … changed since it was enrolled"**: enroll it again with
  `enroll-builder` ([how](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md#your-own-input-builder-for-claudes-saga-jobs)).
- **A Saga submission is past the budget**: the refusal shows what is spent and left and the
  `set-budget` command that renews it.
- **X11 windows do not open**: start Xming, then press **New shell** in the Saga tab; the tab
  says when no X server answers.

**Claude**

- **The panel says Claude Code is not installed**: install it, then run `claude` once in a
  terminal to sign in ([how](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md#claude-in-the-app)); in WSL, inside WSL.
- **Claude says the local tools are not installed**: install them in Settings → **Local
  calculations**. Claude cannot install them.
- **A cloud session's push was refused**: install the [Claude GitHub App](https://github.com/apps/claude)
  on the investigation's repository, then ask Claude to tell the session to push again; its
  results wait there.
