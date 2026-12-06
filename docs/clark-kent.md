# Clark Kent

A policy analysis and cleanup bot for the CRM. Input is a 52-column policy export; toggle columns decide which steps run
per row.

**Pipeline steps** (CK-1 to CK-5): open the policy, update the finance program, remove unprocessed payments, set card on
file or monthly invoice, schedule finance payments.

**Analysis (CK-A).** Reads the policy end to end and scores it against a checklist: payment history and first payment,
product and pricing, term, VIN decode, mileage, address (geocoded and verified), email validity, status, eligibility,
and the sales call recordings from the dialer. Each check is its own module in `source/ck_a_*.py`.
`analysis_findings.py` turns the checks into a plain-English verdict and an HTML email.

Output: `{input}_COMPLETE_REMOVE_PROCESSED.csv` (summary columns plus an echo of the input).

Code: [`bots/clark-kent/`](../bots/clark-kent/). Column rubric: [`CLARK_KENT_COLUMN_RUBRIC.md`](../bots/clark-kent/CLARK_KENT_COLUMN_RUBRIC.md).
Knowledge base: `knowledge-base/Projects/Remove Processed Payments Bot/`.
