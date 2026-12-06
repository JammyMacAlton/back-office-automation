---
tags:
  - template
  - bot
  - checklist
---
# 07 Checklist for Next Bot

> Merges Obsidian wireframe workflow + `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\docs\BOT_DISSECTION_WORKFLOW.md`

## 1. Scaffold + extract

- [ ] Run `python tools/new_bot.py "{Bot Name}" --category "{Zone}"`  
  `[OPTIONAL]` `--exe "C:\path\to\Bot.exe"` for dissection
- [ ] Or copy `bots/_template/` → `bots/{Bot Name}/`
- [ ] Fill `bot_manifest.json`: id, name, version, badge, color, category, capabilities, inputs, outputs
- [ ] Add **`results_ui`** block if hub should show live columns/tabs/counters
- [ ] Register in `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots.json`

## 2. Read bytecode / reconstruct source (if from .exe)

- [ ] Extract to `dissection/` (script never touches original .exe elsewhere)
- [ ] Decompile or manual bytecode → `recovered_src/` or `source/`
- [ ] Keep disassembly dumps out of commits (see `.gitignore`)

## 3. Wire Command Center contract

- [ ] Implement `adapter.py`: `validate`, `start`, `stop`, `status`, `force_stop`
- [ ] Push `progress` / `result` / `done` / `error` on `event_queue` — never block caller
- [ ] Reuse recovered worker/scrape functions — do not reimplement portal logic in adapter
- [ ] Pick adapter pattern: Custom \| FrameworkBotAdapter \| ClarkKentAdapter (see [[01 Architecture]])
- [ ] Chain modules: `{core}`, `twilio_notify`, `[email_notify]`
- [ ] Set `complete_suffix`, `archive_names`, counter builder, finish summary

## 4. Secrets and output data

- [ ] Credential files in `.gitignore` (`config.txt`, `.env`, …)
- [ ] Add bot-specific output filename patterns if new (card/account data)
- [ ] Pre-commit: `git status` — no PAN, account numbers, or passwords in diff

## 5. Test before hub UI

- [ ] Smoke: `validate()` with small test CSV
- [ ] Short `start()` / `status()` cycle (safe data only)
- [ ] Launch Command Center — bot appears in correct **zone** (manifest `category`)
- [ ] Drawer opens, Start Run kicks `adapter.start()`, counters move, COMPLETE written

## 6. Obsidian documentation (this vault)

- [ ] Copy `Templates/Bot Wireframe Template/00–09` → `Projects/{Bot Name}/`
- [ ] Replace all `{placeholders}`; delete `[OPTIONAL]` sections that do not apply
- [ ] Add **Canonical install (E:)** path block
- [ ] Fill **04 Process Steps** + **08 Failsafes** from source (deepest notes)
- [ ] Add link in [[Bot Wireframes Index]]
- [ ] Update [[Code Audit Summary]] if new adapter pattern or notification type

## 7. Versioning (required)

- [ ] Bump `bot_manifest.json` version on every source change. Never leave `1.0.0` after the first edit. Hub card shows `{Name} v{version}`.

## 8. Shared QoL pass (source bots)

- [ ] QoL-01: `{input}_COMPLETE_{TAG}.csv` beside input
- [ ] QoL-02: Live ETA (if multi-row + tracker wired)
- [ ] QoL-03/04: Step delay ceiling + settle-aware pause
- [ ] QoL-05: Live counters match manifest `counter_order`
- [ ] QoL-06: Archive prior COMPLETE to `source/runs/`
- [ ] QoL-N1/N2: Twilio summary + `send_sms` toggle
- [ ] QoL-N3: RAM Efficiency if capability declared **and adapter wired**
- [ ] QoL-N4: Email + `send_email` toggle if `email_notify.py` present

## 9. Post-run feedback (QoL-N8)

- [ ] After first real hub run: skim `source/runs/<run_id>/worker_*.log` + COMPLETE CSV
- [ ] Add bot-specific rows to **09 Quality of Life → Bot run feedback**
- [ ] Update fleet [[Projects/Command Center Hub/08 Bot Run Feedback Loop|08 Bot Run Feedback Loop]] if error pattern applies to multiple bots
- [ ] Optional: `python command_center/sync_run_feedback.py` to append **Run log index** row
- [ ] Before the next code fix: diff failures against **Success template** in fleet note

## Reference bots by complexity

| Level | Bot | Use for |
|-------|-----|---------|
| Framework | [[Projects/Apply to PrivateCompany1/00 Overview\|Apply to PrivateCompany1]] | FrameworkBotAdapter, results_ui, email |
| Max features | [[Projects/Remove Processed Payments Bot/00 Overview\|Clark Kent]] | XLSX, tabs, toggles, rubric |
