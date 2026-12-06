# Dialer export

Builds the call lists that go to the PrivateCompany7 dialer.

- **Phone dedupe** (`dialer_phone_dedupe.py`): the same number never appears twice. First row wins in the list's own
  priority order; a repeated secondary phone is blanked rather than dropping the row.
- **Recipients allow-list** (`dialer_recipients.py`): lists only go to approved addresses, with a JSON receipt.
- **Lists stay raw.** The export never reshapes a list, and any change to dialer or contact lists needs the
  collections manager's written approval.
- `auto_LIST_ID_A.py` runs the scheduled delinquent-dialer send with its own Saturday and peer-PC guards.

Code: [`pc2-cron-chain/`](../pc2-cron-chain/).
