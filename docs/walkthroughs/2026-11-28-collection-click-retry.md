# Walkthrough: collection cron "click intercepted" errors (2026-11-28)

**Bot:** PrivateCompany2 Collection Cron, which charges scheduled loan payments in the loan platform.
**Found and fixed by:** Grok Bot. **Approved by:** the owner ("there should not be any errors like that").

## Symptom

A Saturday run had 24 errors reading *"Retried once (no attempt showed from the first click): element click
intercepted ... modal background"*. The same error had appeared every day for 10 days, 4 to 24 times a day.

## What the walkthrough and evidence showed

- **Nobody was charged.** The 24 loans were checked against the reporting tool's transaction export (PrivateCompany6),
  which did have every capture and every decline from that run. None of the 24 had a transaction.
- **Same root cause as Loan Mod three days earlier.** The bot's snapshots showed the Confirm box still open in a 784 × 441
  headless window.
- **The retry wasn't really a retry.** Going to the same URL with only a different `#section` doesn't reload the page.
  The leftover dark backdrop then blocked the MAKE PAYMENT button.

## Fix (about 100 lines)

1. Headless workers open at 1920 × 1080, the same fix as Loan Mod.
2. Reloading the loan page now does a real fresh load: close any open boxes, then load the URL without the `#section`.
   It never uses the browser's refresh, which can re-send a form.
3. A short settle pause after the Confirm box appears, before the submit click.
4. If MAKE PAYMENT is covered: close boxes, reload once, re-open and retype the amount, and click once more. If it's
   blocked a second time, it's an error. All of this happens **before** the submit, and the Confirm submit is never
   clicked twice.

## Proof before deploy (offline, no live site)

- The existing suite passed 108/108 before and after. With 10 new tests the full suite passed 118/118.
- **Old vs new on the same mocked paths:** clean capture, decline, already attempted, already paid, escalation over the
  limit, bank transfer, and payment not available. Status, label, message, clicks, page loads, refresh counts and the
  results CSV bytes were all identical. The only difference was the intended half-second pause on loans that reach
  submit, about 50 seconds a run.
- Deployed only after that day's chain had finished with a PASS. Backup and rollback steps were written down, and the hub
  and deployed copies were matched by SHA-256 hash.

## Watched on the next run

No "click intercepted" errors, and the "no answer" count went down with the full-size window.
