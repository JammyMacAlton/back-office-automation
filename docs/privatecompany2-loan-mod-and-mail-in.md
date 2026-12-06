# PrivateCompany2 Loan Mod and the Mail-In step

**Loan Mod bot.** Posts loan-modification discounts and mail-in payments on PrivateCompany2 from a Loan Id + Amount CSV. Payments
over the escalation limit are skipped unless a hub toggle allows up to the platform cap. Accounts with no payment history
are skipped. Output: `{input}_COMPLETE_LOANMOD.csv`. An interactive workflow map is in `bots/privatecompany2-loan-mod/docs/`.

**Mail-In step** (`pc2-cron-chain/privatecompany2_mailin.py`). After Auth Cron, the chain finds every loan that was processed in the
CRM but declined on today's PrivateCompany2 collection run, and posts the PrivateCompany2 amount (not the CRM amount, which includes a fee)
through the Loan Mod bot. Odd cases are skipped and listed for a person (`mailin_needs_person.py`). Pure logic, unit
tested, no browser or Excel in the decision code.

Code: [`bots/privatecompany2-loan-mod/`](../bots/privatecompany2-loan-mod/), [`pc2-cron-chain/privatecompany2_mailin.py`](../pc2-cron-chain/privatecompany2_mailin.py).
