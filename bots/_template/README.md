# Bot template

Copy this folder to `bots/<New Bot Name>/`, then:

1. Replace/add your bot `source/` (and `run_bot.bat` if useful for solo runs)
2. Edit `bot_manifest.json` (`id`, name, inputs, outputs, capabilities, `category`)
3. Implement `adapter.py` per `docs/BOT_PLUGIN_CONTRACT.md`
4. Append `{ "id": "...", "folder": "<New Bot Name>", "enabled": true }` to hub `bots.json`
5. Add a short `README.md` (what it does, input, output, how to run)

**Category tip:** payment gathering / match bots should use `"category": "Payment Sourcing Tasks"` so they appear in that Command Center zone. Leave `"Other"` for unrelated bots.

Command Center should pick it up with **no** core UI changes if the Run panel is manifest-driven.
