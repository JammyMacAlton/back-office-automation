---
tags:
  - project
  - command-center
  - adding-bots
---
# 06 Adding Bots

1. Copy `bots/_template/` → `bots/<New Bot Name>/`
2. Add `source/` + implement scrape logic
3. Fill `bot_manifest.json` (id, category, inputs, outputs, capabilities)
4. Implement `adapter.py` (validate, start, stop, status)
5. Append to `bots.json` with `"enabled": true`
6. Add `input_template.csv` + README
7. **Shared QoL pass:** COMPLETE naming, Twilio toggle, RAM Efficiency (source adapters)
8. Obsidian 00–09 under `Projects/<Name>/`
9. Smoke test from Command Center Start drawer

See [[Bot Wireframes Index]].
