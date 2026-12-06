# Walkthrough: cancellation cron on the CRM's new screens (2026-12-04)

**Bot:** the CRM cancellation cron, which cancels policies in the CRM (PrivateCompany1) from a daily list.
**Walked through by:** Claude. **Approved by:** the owner, for one real cancel.

## Why

The CRM rolled out new screens. A browser bot that clicks fields by name can break silently when a site changes, so the
cron wasn't trusted again until its whole path was checked on the new screens.

## Step 1: read-only check

Headless browser, the bot's login. Checked one by one:

- The cancel action still exists, and the cancel form opens.
- The cancel-date field, the reason drop-down and the notes box are all present, visible and enabled.
- The reason list is still a normal drop-down (15 reasons), not the new tile style the bot couldn't click.
- The Cancel Policy button is present and clickable.

## Step 2: the bot's own form-fill, not submitted

The bot's own form-fill function was run on a real policy. Date, reason and notes all landed in the right fields, and
the button was ready. **Nothing was submitted.**

## Step 3: one real cancel, on the owner's say-so

The owner then asked for one real end-to-end cancel, on a policy the owner picked. It used the bot's own
cancel function with the same values as the previous day's run:

- The bot reported success.
- **Then the policy was re-read:** its status had changed from Active to Canceled.

## Something the walkthrough found

The bot reports success right after clicking submit. It never re-reads the policy status, so a submit that failed
silently would still count as a success. That was flagged to the owner as a possible false positive, and the code was
left alone because that's the owner's call. The owner's standing rule is **no false positives**: a result counts as a
success only with proof from the site.
