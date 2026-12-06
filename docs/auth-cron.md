# Auth Cron (Auth Inhouse and Auth Cron steps)

Authorizes customer payments in the CRM, by credit card or paper check. The chain runs it twice a day from two sheets.

**Input.** Quote ID, policy number and amount, plus payment type and method source from the drawer.

**Routing.** For each policy the bot opens the payments grid and decides:

| Situation | Action | Status |
|---|---|---|
| Already processed today | skip | `duplicate` |
| Declined today | skip | `declined` |
| Same-day row not processed, card on file | edit and authorize that row | `processed` / `declined` |
| Otherwise | Add Payment, pick the method, authorize | `processed` / `declined` |

**Output.** `{input}_COMPLETE_AUTH.csv` with 12 columns (worker, quote, policy, amount, payment type, method source,
available methods, status, reason code, reason detail, message, timestamp).

**Safety.** If Authorize is clicked but the result cannot be read, the row is held out of the results and flagged so a
person checks the payment before anything else runs on it. During a site outage the bot pauses and keeps sending a
heartbeat so the hub does not mistake the pause for a stall.

Code: [`bots/auth-cron/`](../bots/auth-cron/). Knowledge base: `knowledge-base/Projects/Auth Cron/`.
