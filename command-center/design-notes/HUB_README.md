# Command Center — Hub (admin build PC)

Canonical source tree: `OneDrive\Desktop\New UI for Bot Test`

## Launch (admin / your daily use)

Double-click **either** file at the **hub root**:

| File | Notes |
|------|--------|
| `Launch Command Center.bat` | Your usual Desktop name |
| `RUN COMMAND CENTER.bat` | Same behavior |

Both start `dist\Command Center\Command Center.exe` and use scripts under `_internal\dev\` (`activate_or_start_cc.ps1`, `watch_shutdown.ps1`).

Do **not** use old copies under `_internal\dev\dist\`. Do **not** rely on Python dev mode unless the portable exe is missing.

## Hub vs shared folder launchers

Hub and **Data Shared Drive** use **different launcher files** on purpose — folder layouts differ.

| Location | Launchers | Helper scripts |
|----------|-----------|----------------|
| Hub (this folder) | `Launch Command Center.bat`, `RUN COMMAND CENTER.bat` | `_internal\dev\activate_or_start_cc.ps1`, `watch_shutdown.ps1` |
| Data Shared Drive | Same names at **shared root** | `activate_or_start_cc.ps1`, `watch_shutdown.ps1` at shared root |

Publish copies `_internal\dev\RUN COMMAND CENTER (shared).bat` → shared `RUN COMMAND CENTER.bat`. It does **not** copy hub launchers verbatim.

Run **`_admin\CHECK_LAUNCHERS.bat`** before publish to catch broken `.bat` syntax or LF-only line endings.

## First run checklist

1. Open a bot — node must **not** say "Failed to load"
2. Click **Use template** or **Browse** for a CSV (Start stays disabled without input)
3. Yellow warning in drawer = missing `Config.txt` / `.env` — fix before running
4. **Start Run** — within ~10s the RAM chip should show Chrome + driver counts > 0

## Publish to team

1. Edit bots here on the hub.
2. Ask coworkers to close Command Center.
3. Run **PUBLISH TO SHARED DRIVE.bat** (or **PUBLISH ALL.bat**).
4. Coworkers wait for OneDrive, then **RUN COMMAND CENTER.bat** on the shared copy.

See `README_SHARED_DRIVE.md` (internal, not included) for coworker-facing docs (copied to the shared folder on publish).

## Fleet daily digest (on demand)

Rolling **24h** digest — **What's New** (by product) plus a plain-English **Shipped** list from `patch_notes.json` (no run telemetry in the default report):

```text
python command_center/fleet_daily_digest.py
python command_center/fleet_daily_digest.py --hours 24 --write-desktop
```

Plain text goes to stdout; use `--html-out` for the email-style HTML draft.

**Odoo copy-paste:**

```text
python command_center/fleet_daily_digest.py --hours 24 --write-desktop --copy-odoo
```

- **Plain (`odoo-plain-out`)** — **best for Odoo Discuss**: double-spaced blocks and `-` bullets (Discuss turns single newlines into spaces).
- **HTML (`odoo-html-out`)** — only `<p>` / `<strong>` (no styled lists); try Knowledge rich fields, or prefer plain for Discuss.
- **`--copy-odoo`** — copies the plain Odoo body to the Windows clipboard.

`--json` still includes optional fleet run stats for debugging.
