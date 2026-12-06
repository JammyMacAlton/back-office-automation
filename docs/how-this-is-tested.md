# How this is tested

Testing happens in three layers. Each one catches something the others can't.

| Layer | What it answers | How |
|---|---|---|
| **1. Live walkthroughs** | "Does the bot still work on the real site today?" | An agent (Grok or Claude) logs in with the bot's own login in a hidden (headless) browser and walks the exact steps the bot takes. It reads every field and button and saves screenshots. It **stops before Save / Submit / Authorize**, so nothing is changed. |
| **2. Automated rule tests** | "Do the money rules still hold after this change?" | Small pytest files feed the bot fake rows and fake website answers, then check what it did. They cover the cases that can't be created safely on a live site, such as a crash right after a click, a duplicate row, an unclear answer from the site, or an amount over the limit. |
| **3. Proven runs** | "Did the real run do exactly what it should, once?" | After a fix, a small run goes live only with the owner's OK. An agent then re-reads the outside system read-only and checks that every item posted **exactly once** and that skipped items posted nothing. |

Every change also gets a second agent's review on the [AI Bridge](multi-agent-workflow.md) before it ships, and a note
that records the backups, the SHA-256 hashes of the hub and deployed copies, and the test counts.

## Layer 1: live walkthroughs

The rules for a walkthrough:

- **Read-only.** Look, read and screenshot. A walkthrough never clicks the button that commits a change. Anything real
  needs the owner's explicit yes for that one item.
- **The bot's own code path.** Where possible, the walkthrough calls the bot's own functions (for example, its form-fill
  step) and stops just before submit. That way it tests the code that will run, not a hand-written copy.
- **The same browser shape as production.** Headless, same window size, same login. This is how the "tiny headless
  window" problem below was found.
- **Look at the page first.** When a run stalls on a website, the first step is one read-only login and a screenshot,
  before anyone guesses or re-runs.
- **Evidence saved.** Screenshots and the page's own message text go with the finding.

Three real walkthroughs, written up with names and numbers removed:

| Date | Bot | What the walkthrough found |
|---|---|---|
| 2026-11-25 | [Loan-platform mail-in (Loan Mod)](walkthroughs/2026-11-25-loan-mod-save-race.md) | Saves silently refused: a background-request race, then a headless window too small to click the confirm box |
| 2026-11-28 | [Loan-platform collection cron](walkthroughs/2026-11-28-collection-click-retry.md) | The same small-window problem in a second bot, plus a retry that didn't really reload the page |
| 2026-12-04 | [CRM cancellation cron](walkthroughs/2026-12-04-cancellation-new-crm-ui.md) | The CRM changed its screens. The walkthrough checked that every field still existed before the cron was trusted again |

## Layer 2: automated rule tests

In production there are about **4,300 automated test cases in 309 test files** (counted 2026-12-06, duplicate copies
removed):

| Area | Test cases |
|---|---|
| Daily chain (orchestrator, refresh, exports, reports) | ~1,630 |
| Command Center hub | ~200 |
| Bots (payment, conversion, analysis and cleanup bots) | ~2,450 |

A few examples of what they pin down, in plain English:

- A stop that arrives after Authorize was clicked never loses the result, and the row is never clicked again.
- An amount over the limit is skipped and reported, never charged.
- If the site's confirm box doesn't close, the Save was not sent: click Okay once more, then stop with evidence. Never
  submit twice.
- An outage pause keeps a run alive instead of letting the stall watchdog throw away the remaining rows.
- Cleanup ends only process IDs the run started itself.

**Every incident becomes a test.** Test files carry the date of the incident they come from (for example
`test_stop_after_authorize_20261205.py` or `test_save_race_20261125.py`). A fix isn't finished until there's a test
that would have caught it, and the bot's whole suite passes before the fix ships. For example, the collection-cron fix
on 2026-11-28 shipped at 118/118 and the Loan Mod fixes on 2026-11-25 at 56/56, then 64/64.

**Old-vs-new comparison.** For risky changes, the old and new code are run on the same mocked paths (clean capture,
decline, already paid, already attempted, escalation and so on), and the status, message, click counts and output CSV
bytes have to match. The only allowed difference is the intended change.

This repo includes 5 of these test files, the ones that can be shared without real run data. See [Tests](../README.md#tests).

## Layer 3: proven runs

After a money-moving fix:

1. Run only the affected items, with the owner's yes, using the same settings the daily chain uses.
2. Re-read the outside system read-only for every item: one posted row each, and nothing for the items the bot stopped on.
3. Report the exact counts on the Bridge, including anything still not posted and why.

Results emails are built from the bots' own output files, and every count is re-checked before anyone is told a run
is done.
