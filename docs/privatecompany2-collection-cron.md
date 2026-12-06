# PrivateCompany2 Collection Cron

Charges due loans on the PrivateCompany2 loan platform from a Loan Id + Amount CSV.

- Opens each loan, reads the payment history, and skips loans already paid or already attempted today.
- Amounts over the escalation limit are skipped and reported, never charged.
- Workers run as processes through the shared framework adapter (default 4).
- Output: `{input}_COMPLETE_COLLECTION.csv`. The finish summary includes the captured dollar total.

Code: [`bots/privatecompany2-collection-cron/`](../bots/privatecompany2-collection-cron/). Knowledge base: `knowledge-base/Projects/PrivateCompany2 Collection Cron/`.
