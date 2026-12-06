# Walkthrough: loan-platform mail-in saves silently refused (2026-11-25)

**Bot:** PrivateCompany2 Loan Mod, the mail-in step of the daily chain. It posts a mail-in payment as a discount on a
loan in the PrivateCompany2 loan platform.
**Found by:** Claude, with Grok Bot reviewing. **Approved by:** the owner, one step at a time.

## Symptom

The chain's mail-in step reported some loans as "failed twice", and the run stalled. The owner's worry was a double
post, since the bot retries after a failed check.

## Walkthrough 1: read-only

Headless Chrome, the bot's own login, no Apply and no Save.

- For every loan in the run, both the loan's Loan Mod table and its Payment History were read.
- **No double posts.** The bot's submits had left **no row at all**. The two loans that really "failed twice" had
  failed on the platform's own scheduled card charge earlier that morning, not in the bot.
- **Cause 1 (a race).** Choosing "As a Payment" fires two background requests, and typing the amount fires a third. The
  site removes its busy overlay when the *first* one finishes, so the bot could click Save while the amount was still
  being sent. The site then refused the Save inside a pop-up the bot never read, so the bot logged "no portal message".
- **Cause 2 (the stall).** The framework's default stall limit was 90 seconds, and a loan that needs two attempts takes
  about 110. The queue was being thrown away mid-run.

## Fixes, round 1 (approved)

1. Wait until the site's background requests are finished (twice in a row) after each step, and re-check the amount
   before Save. If the amount is still wrong, stop **before** Save.
2. After confirming, read the site's answer inside the pop-up. An explicit refusal is recorded with its reason and never
   retried. If the loan already shows any payment row today, don't submit again: send it to a person.
3. Raise this bot's stall limit to 300 seconds.
4. Any unverified or refused submit saves screenshots and the page text as evidence.

Tests: 12 new, and the bot's suite passed 56/56.

## Proven run (approved)

The affected loans were run again with the chain's own settings, then re-read read-only:

- 3 loans: **exactly one** posted row each, matching the expected amount.
- 2 loans: **nothing posted**. The bot stopped itself before a second Save (fix 1 working).
- No double posts.

## Walkthrough 2: the evidence screenshots

The new evidence screenshots were **784 × 441 pixels**. Headless Chrome ignores "start maximized", so the bot was working
in a tiny window. The site's "Are you sure?" box sat partly off-screen under its dark backdrop, the Okay click never
registered, and so the Save was never sent.

## Fixes, round 2 (approved)

1. Headless browsers now open at 1920 × 1080. Checked on a real headless Chrome: the viewport went from 784 × 441 to
   1904 × 929. Visible-window runs are unchanged.
2. After Okay, wait up to 8 seconds for the box to close. If it's still open, the Save was not sent, so click Okay **one**
   more time. If it's still open after that, stop with evidence and don't retry.
3. The pre-Save amount check reads the *visible* form. A hidden leftover copy had been reading 0.

Tests: 8 more, and the suite passed 64/64. The same small-window problem was then found and fixed in a second bot
(see [2026-11-28](2026-11-28-collection-click-retry.md)).

## What this shows

The automated tests could not have found this. The race and the window size only exist on the real site. The
walkthrough found them without changing anything, and the tests now pin the fixes so they can't come back.
