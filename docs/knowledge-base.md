# Knowledge base (Obsidian)

The vault is the design record for the whole fleet. Agents and people read it before changing a bot.

- **Per-bot wireframes** (`Projects/<bot>/00`–`10`): overview, architecture, UI, input and output, process steps,
  multi-worker model, file map, checklist for the next bot, failsafes, quality-of-life features, analysis.
- **Fleet catalogs** (`Fleet/`): every failsafe (`FS-*`) and quality-of-life (`QoL-*`) ID is defined once, with a
  coverage map of which bot documents it and an audit of which bot implements it.
- **Templates** (`Templates/`): scaffolds for a new bot that cite the fleet catalogs instead of redefining them.

Only workflow and architecture notes are included here. Run logs, session logs and notes with run data were left out
(see the vetting report). Some wiki links point to notes that were not included.

Vault: [`knowledge-base/`](../knowledge-base/). Start at [`Home.md`](../knowledge-base/Home.md).
