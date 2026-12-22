---
name: chembook-settings
description: "Every setting in Chembook3D's Settings and where it is kept: energy unit (kcal/mol, kJ/mol, eV, hartree), theme, hydrogens, steric map colours, CREST conformers kept, Tidy arrow length, Saga log-out time, local job cores and memory, and the investigation's temperature, frequency cutoff, standard state (1 atm or 1 M) and geometry tolerances. Use when the person asks how to change how something is shown or computed."
---

<!-- Written by scripts/make_skills.py from the docs; do not edit. -->

The text below is Chembook3D's own documentation (README and user guide), copied by
`scripts/make_skills.py`. It is written to the person: "you" is the person, and "Claude" is you.
Answer from it, in a few sentences, with its exact button names, menu paths and commands; never
add a step it does not have. Give the link to the section you used. If it does not answer the
question, say so and point to the [user guide](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md).

Some of these you can set with the notebook tools when the person asks (the thermochemistry); the rest only the person changes, in Settings.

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
  [Calculations on this computer](https://github.com/jonas-ekeli/Chembook3D/blob/main/docs/user-guide.md#calculations-on-this-computer)), and the **Cores** and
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
