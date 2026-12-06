# Safety design

| Guardrail | Where | Why |
|---|---|---|
| Dry run by default; two switches to go live | `chain.py`, chain config | Nothing charges by accident |
| Hard stop on any failed step | `chain.py` | A bad refresh never feeds a charging bot |
| Once-a-day locks, owner-only override | `chain.py`, `panel.py` | No double charges from a re-run |
| Input checks and reject files | `chain.py`, `thresholds.py` | Bad rows are explained, not run |
| Preflight wrong-copy and in-use checks | `pc2-sheet-refresh-bot/scripts/preflight.ps1` | Never refresh the wrong file or someone's open edit |
| Safety copy + exactly one save | `final_save_once.ps1`, `ita_update.py` | A failed verify leaves the workbook untouched |
| Filter guard | `pc2_filter_guard.ps1` | Never paste into a filtered sheet |
| PID-only cleanup | `procsafe.py` | Never end a process by name; refuse Excel, hub, agent app, Windows |
| Bounded subprocesses | `procsafe.py` | A hung drive cannot pile up stuck shells |
| Chain owner file | `chain_owner.py`, `shared_sends.py` | Only one PC runs the chain and sends a list per day |
| Lost-result hold | Auth Cron worker | A click with no readable result is flagged, not retried |
| Escalation limits | PrivateCompany2 bots | Large amounts are skipped and reported |
| Approval gates | AI Bridge board, standing orders | Money, CRM writes, dialer lists and bot runs need a named person's OK |
| Verified reporting | `results_email.py`, agents' checks | Every number in a report comes from an output file |

Agents follow written standing orders on top of this: ask before killing anything (by PID only), never type into a
person's open workbook or browser, back up and prove SHA-256 hashes across hub and deployed copies, write a bridge note
for every change, and prove a fix the way production runs it before calling it done.
