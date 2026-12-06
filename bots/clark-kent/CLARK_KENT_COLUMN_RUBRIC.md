# Clark Kent — column rubric

Excel **Input** sheet columns **A–BG** mapped to CK pipeline steps.
Auto-regenerated when you click **Use template** in Command Center.

## Driver columns (CK steps)

| Col | Field | CK | Notes |
|-----|-------|-----|-------|
| **A** | **QuoteId** | **CK-1** | Required |
| **C** | **CoverageName** | **CK-7** | CK-7 plan row; Metal with J=PrivateCompany VSC; PrivateCompany3 (Autoplan 3) with J=PrivateCompany Auto |
| **F** | **Email** | **CK-A** | CK-A-07 Validate Email on contact when Run_Analysis=Y |
| **J** | **ProductName** | **CK-7** | CK-7 product filter dropdown |
| **L** | **ContractNumber** | **CK-9** | CK-9 admin contract search key (PrivateCompany1 Administration) |
| **M** | **OptionList** | **CK-9** | After plan select: match each name to #cblRateOptions (e.g. Addon 1 +, BRANDED TITLE); select all matches; no match → soft skip |
| **P** | **TotalCost** | **CK-9 / CK-7** | P≤cap limited price → **monthly** × term (+ **AP**): FS-B29/FS-B32 use **35** or **48** only (**Autoplan 1** + **PrivateCompany Home** → **35**; Autoplan 4/EPT/Autoplan 3 → **48**). CK-9 admin home tiers may still use 12/24/36 labels. P>cap limited price = **full retail** (no multiply). See the internal SOP `PCA_DUAL_INPUT_CK7_SOP.md` (not included: built on real policies). |
| **T** | **FinancePaymentAmount** | **CK-7 / CK-9** | FS-B31: on log exports **T** often equals **P** (both monthly). Premium uses **P** when set; if **P** blank uses **T**. COMPLETE **Premium_If_Using_T** when P≠T (pilot). See the internal note `PREMIUM_MATH_SPOT_CHECK.md` (not included: built on real policies). |
| **Y** | **BillingStreet** | **CK-A** | CK-A-08 export parity + unit check (column Y) |
| **Z** | **BillingCity** | **CK-A** | CK-A-08 city vs zip spelling (column Z) |
| **AA** | **BillingState** | **CK-A** | CK-A-08 address check (column AA) |
| **AB** | **BillingPostalCode** | **CK-A** | CK-A-08 city lookup key (column AB) |
| **AF** | **FinanceFirstPaymentDate** | **CK-5 / CK-6** | CK-5 schedule; CK-6 First Pmt (direct when Run_UpdateFirstPmtDate=Y/Yes) + Next Pmt (+1 mo when Run_UpdateNextPmtDate=Y/Yes) |
| **AK** | **FinanceAccountNumber** | **CK-8** | CK-8 loan ID source from export; written to Financing tab when BE blank/Y |
| **AS** | **ProgramName** | **CK-2** | CK-2 program value; blank → PrivateCompany |
| **AW** | **Run_FinanceProgram** | **CK-2** | Blank/Y run; N skip |
| **AX** | **Run_RemoveUnprocessedPayments** | **CK-4** | Blank/Y run; N skip (always runs after CK-7) |
| **AY** | **Run_CCUpdate** | **CK-3** | Blank/CC; Monthly Invoice; N skip |
| **AZ** | **Run_SchedulePayments** | **CK-5** | Blank/0→60 mo; N skip; Term (X) passthrough only |
| **BA** | **Run_UpdateFirstPmtDate** | **CK-6** | Y/Yes run CK-6 First Pmt (=AF) when FinanceFirstPaymentDate set; blank/N skip; legacy files without column mirror Run_UpdateNextPmtDate |
| **BB** | **Run_UpdateNextPmtDate** | **CK-6** | Y/Yes run CK-6 Next Pmt (=AF+1 mo) when FinanceFirstPaymentDate set; blank/N skip |
| **BC** | **Run_PIF_Update** | **CK-PIF** | Yes/Y = PIF→Financed; blank/N skip (not export col I) |
| **BD** | **Run_CorrectProduct** | **CK-7** | **Y** for auto (**PrivateCompany2 VSC**) and home (**PrivateCompany Home** — tier at 36 Months + **M** options, FS-B30). Raw paste: Y or blank when auto-map defaults Y |
| **BE** | **Run_ID** | **CK-8** | Blank/Y run CK-8 when AK set; N skip |
| **BF** | **Run_AdminCorrectCoverage** | **CK-9** | Y/Yes run CK-9 when ContractNumber + J/C/P set; blank/N skip |
| **BG** | **Run_Analysis** | **CK-A** | Y/Yes run CK-A read-only analysis (email + address); skips CK-2..CK-9 mutations |
| **BH** | **Run_SalesLogPCA** | **CK-7 prep** | **Optional** for raw M2M paste (FS-B29 auto-map often enough). Y/Yes forces map; blank **Run_CorrectProduct** may default Y when eligible. **Leave blank** on filtered final PCA |

## Full column list (A–BG)

| Col | Field | CK | Notes |
|-----|-------|-----|-------|
| **A** | **QuoteId** | **CK-1** | Required |
| B | EffectiveDate | — |  |
| **C** | **CoverageName** | **CK-7** | CK-7 plan row; Metal with J=PrivateCompany VSC; PrivateCompany3 (Autoplan 3) with J=PrivateCompany Auto |
| D | Mobile | — |  |
| E | AssignedTo | — |  |
| **F** | **Email** | **CK-A** | CK-A-07 Validate Email on contact when Run_Analysis=Y |
| G | AgentCode | — |  |
| H | SecondAgentCode | — |  |
| I | FinanceStatus | — |  |
| **J** | **ProductName** | **CK-7** | CK-7 product filter dropdown |
| K | Status | — |  |
| **L** | **ContractNumber** | **CK-9** | CK-9 admin contract search key (PrivateCompany1 Administration) |
| **M** | **OptionList** | **CK-9** | After plan select: match each name to #cblRateOptions (e.g. Addon 1 +, BRANDED TITLE); select all matches; no match → soft skip |
| N | FirstName | — |  |
| O | LastName | — |  |
| **P** | **TotalCost** | **CK-9 / CK-7** | P≤cap limited price → **monthly** × term (+ **AP**): FS-B29/FS-B32 use **35** or **48** only (**Autoplan 1** + **PrivateCompany Home** → **35**; Autoplan 4/EPT/Autoplan 3 → **48**). CK-9 admin home tiers may still use 12/24/36 labels. P>cap limited price = **full retail** (no multiply). See the internal SOP `PCA_DUAL_INPUT_CK7_SOP.md` (not included: built on real policies). |
| **T** | **FinancePaymentAmount** | **CK-7 / CK-9** | FS-B31: on log exports **T** often equals **P** (both monthly). Premium uses **P** when set; if **P** blank uses **T**. COMPLETE **Premium_If_Using_T** when P≠T (pilot). See the internal note `PREMIUM_MATH_SPOT_CHECK.md` (not included: built on real policies). |
| Q | FinanceNumPmtsMade | — |  |
| R | VehicleClass | — |  |
| S | VIN | — |  |
| T | FinancePaymentAmount | **CK-7 / CK-9** | FS-B31 monthly when P blank; often equals P on sales log |
| U | FinanceMethod | — |  |
| V | DateSoldTime | — |  |
| W | PlanType | — |  |
| **X** | **Term** | **CK-7** | **35** or **48** for PrivateCompany2 + Financing (`rcbFinanceMonths`). Sales log often has **36** for Standard — bot uses **35** (matches PrivateCompany2 `quote_term`). Not legacy Y/N (**AZ** = CK-5). Blank/0 → plan family default. FS-B32 after coverage save. |
| **Y** | **BillingStreet** | **CK-A** | CK-A-08 export parity + unit check (column Y) |
| **Z** | **BillingCity** | **CK-A** | CK-A-08 city vs zip spelling (column Z) |
| **AA** | **BillingState** | **CK-A** | CK-A-08 address check (column AA) |
| **AB** | **BillingPostalCode** | **CK-A** | CK-A-08 city lookup key (column AB) |
| AC | Make | — |  |
| AD | Model | — |  |
| AE | Year | — |  |
| **AF** | **FinanceFirstPaymentDate** | **CK-5 / CK-6** | CK-5 schedule; CK-6 First Pmt (direct when Run_UpdateFirstPmtDate=Y/Yes) + Next Pmt (+1 mo when Run_UpdateNextPmtDate=Y/Yes) |
| AG | CancelDate | — |  |
| AH | ReasonForCancel | — |  |
| AI | AlternatePhone | — |  |
| AJ | FundingAmount | — |  |
| **AK** | **FinanceAccountNumber** | **CK-8** | CK-8 loan ID source from export; written to Financing tab when BE blank/Y |
| AL | RenewalDate | — |  |
| AM | CampaignName | — |  |
| AN | Odometer | — |  |
| AO | SalesRepManager | — |  |
| AP | DownPaymentAmount | — |  |
| AQ | ListID | — |  |
| AR | CancelEffectiveDate | — |  |
| **AS** | **ProgramName** | **CK-2** | CK-2 program value; blank → PrivateCompany |
| AT | TOName | — |  |
| AU | FinanceRemitStatus | — |  |
| AV | ResponseCode | — |  |
| **AW** | **Run_FinanceProgram** | **CK-2** | Blank/Y run; N skip |
| **AX** | **Run_RemoveUnprocessedPayments** | **CK-4** | Blank/Y run; N skip (always runs after CK-7) |
| **AY** | **Run_CCUpdate** | **CK-3** | Blank/CC; Monthly Invoice; N skip |
| **AZ** | **Run_SchedulePayments** | **CK-5** | Blank/0→60 mo; N skip; Term (X) passthrough only |
| **BA** | **Run_UpdateFirstPmtDate** | **CK-6** | Y/Yes run CK-6 First Pmt (=AF) when FinanceFirstPaymentDate set; blank/N skip; legacy files without column mirror Run_UpdateNextPmtDate |
| **BB** | **Run_UpdateNextPmtDate** | **CK-6** | Y/Yes run CK-6 Next Pmt (=AF+1 mo) when FinanceFirstPaymentDate set; blank/N skip |
| **BC** | **Run_PIF_Update** | **CK-PIF** | Yes/Y = PIF→Financed; blank/N skip (not export col I) |
| **BD** | **Run_CorrectProduct** | **CK-7** | **Y** for auto (**PrivateCompany2 VSC**) and home (**PrivateCompany Home** — tier at 36 Months + **M** options, FS-B30). Raw paste: Y or blank when auto-map defaults Y |
| **BE** | **Run_ID** | **CK-8** | Blank/Y run CK-8 when AK set; N skip |
| **BF** | **Run_AdminCorrectCoverage** | **CK-9** | Y/Yes run CK-9 when ContractNumber + J/C/P set; blank/N skip |
| **BG** | **Run_Analysis** | **CK-A** | Y/Yes run CK-A read-only analysis (email + address); skips CK-2..CK-9 mutations |
| **BH** | **Run_SalesLogPCA** | **CK-7 prep** | Optional raw M2M map; leave blank on filtered PCA (see dual-input section) |

## PCA — dual input (filtered vs raw sales log)

Full SOP: `PCA_DUAL_INPUT_CK7_SOP.md` (internal, not included).

### Path A — Filtered final PCA / admin export

1. **Auto only:** **J** = `PrivateCompany2 VSC`; **C** / **P** from export; **`Run_CorrectProduct=Y` (BD)**; **BH blank**.
2. **Home:** **J** = `PrivateCompany Home`; **BD=Y** runs CRM CK-7 (PrivateCompany Home tier, 36 Months, **M** options ticked — FS-B30); **BF=Y** + **L** runs admin CK-9 first.
3. FS-B29 handles term/premium when P ≤ cap limited price (auto CK-7 or CK-9 retail).

### Path B — Raw master sales log (mixed home + auto)

1. Paste log columns (QuoteId, CoverageName, ProductName, TotalCost, Term, DownPaymentAmount, …).
2. Do **not** formula-fill `PrivateCompany2 VSC` on home rows. **BH optional** — M2M **ProductName** auto-maps (FS-B29).
3. **`Run_CorrectProduct`**: Y, or leave blank when BH=Y / auto-map defaults Y for eligible rows; **N** forces skip.
4. Bot maps auto → **PrivateCompany2 VSC** (CRM CK-7 when BD=Y), home → **PrivateCompany Home** (CRM CK-7 skipped — CK-9 admin only).
5. COMPLETE may include **ProductName_Resolved**, **SalesLogPCA_Class**, **SalesLogPCA_CRM_CK7** when mapping ran.

Preflight: `_internal/dev/validate_pca_dual_input.py`. QuoteId join: `_internal/dev/join_privatecompany2_loan_quoteids.py`.

### CK-7 finance months pilot (FS-B32)

**Autoplan 1:** policy summary may still show **36 Mo / Term Months 36** — that is normal coverage display. Success = **Financing tab Finance Months = 35** (and premium math × **35**). Do not expect the policy face and Finance Months to match.

1. One **auto** row: **BD=Y**, **PrivateCompany2 VSC**, **C** + **P**; **X=48** (EPT) or blank Standard → expect **35** or **48** on Financing.
2. Preflight targets: `python _internal/dev/validate_ck7_finance_pilot.py "PCA dual-input CK7 pilot.csv"`.
3. Worker log (**CK-7**): `Saving coverage first`, then `Finance months already …` or `FS-B32`, then premium or `Change Total Premium skipped (FS-B32 finance months)`.
4. COMPLETE: **FinanceMonths_Expected**, **FinanceMonths_Live**, **FinanceMonths_Aligned** when CK-7 ran.

## CK-9 — home vs auto (do not mix terms)

**Metal** means **auto VSC only** (CRM CK-7: PrivateCompany VSC / financed PrivateCompany2 auto). There are **no metal home plans**.

| **J (ProductName)** | Program | Admin tier | Example **C (CoverageName)** | Term **X** |
|---------------------|---------|------------|------------------------------|------------|
| **`PrivateCompany Home`** | Home warranty | **L2*** (asterisk after the 2) | `Homeplan 2` / `Homeplan 2 Plus`, … → admin **`Homeplan 2 L2*`**, **`Homeplan 2 Plus L2*`**; CSV `Electronics` → **Consumer Electronics L2*** | Usually **36** (12/24 allowed) |
| **`PrivateCompany2 VSC`** | Financed **auto** VSC | ***L3*** | `Autoplan 2`, `Autoplan 3`, `Autoplan 4`, `Autoplan 1` | **35** (Standard) or **48** (EPT/Autoplan 4/Autoplan 3) on Financing months |

- Home M2M / `PrivateCompany Home M2M` is **not** `PrivateCompany Home` for CK-9 — use the export product that matches PrivateCompany1 Admin.
- Never put home coverage on a PrivateCompany2 VSC row or auto coverage on an PrivateCompany Home row.

**Admin label shape:** **Home** = `{PlanName} L2*` (asterisk **after the 2**, e.g. `Homeplan 2 L2*`). **PrivateCompany2 auto** = `{PlanName} *L3` (asterisk **before** L3, e.g. `Autoplan 2 *L3`). Home coverage filter may show plan name only; grid row must match the full **L2*** label.

## CK-9 OptionList (column M)

After CK-9 selects a coverage plan row on **Change Coverage**, PrivateCompany1 Admin may show optional add-ons in `#cblRateOptions` (e.g. `BRANDED TITLE - fee`, `Addon 1 + - $0.00`). Column **M** drives which checkboxes to tick.

### Format (multiple options)

Separate option names with **comma**, **semicolon**, or **pipe**:

| M (OptionList) | Bot selects |
|----------------|-------------|
| `Addon 1 +` | Addon 1 + only |
| `BRANDED TITLE, Addon 1 +` | Both, if both appear on screen |
| `BRANDED TITLE|Addon 1 +` | Same as comma-separated |

Match is case-insensitive on the label **before** the price suffix (`Addon 1 + - $0.00` → `Addon 1 +`).

### Behavior

| Situation | Action |
|-----------|--------|
| M blank | Skip options step |
| M set, no `#cblRateOptions` on screen | Skip (log) |
| M name matches a checkbox | Select it (all matches when multiple in M) |
| M name has no match | Soft skip that name — continue row |
| Checkbox already checked | Leave checked, log already checked |

| Product | When **M** runs |
|---------|-----------------|
| **PrivateCompany2 VSC** | After plan row select on **Change Coverage Level**, **before** retail (`P`) and Save |
| **PrivateCompany Home** | **After** **L2*** plan change is **Saved** — open **Modify Policy → Change Coverage Options**, tick **M**, Save again |

No contract-detail page scrape — **M only** (checkbox labels from `#cblRateOptions`).

## Driver cheat sheet

A=QuoteId CK-1 | C=CoverageName CK-7 | F=Email CK-A | J=ProductName CK-7 | L=ContractNumber CK-9 | M=OptionList CK-9 | P=TotalCost CK-9 / CK-7 | Y=BillingStreet CK-A | Z=BillingCity CK-A | AA=BillingState CK-A | AB=BillingPostalCode CK-A | AF=FinanceFirstPaymentDate CK-5 / CK-6 | AK=FinanceAccountNumber CK-8 | AS=ProgramName CK-2 | AW=Run_FinanceProgram CK-2 | AX=Run_RemoveUnprocessedPayments CK-4 | AY=Run_CCUpdate CK-3 | AZ=Run_SchedulePayments CK-5 | BA=Run_UpdateFirstPmtDate CK-6 | BB=Run_UpdateNextPmtDate CK-6 | BC=Run_PIF_Update CK-PIF | BD=Run_CorrectProduct CK-7 | BE=Run_ID CK-8 | BF=Run_AdminCorrectCoverage CK-9 | BG=Run_Analysis CK-A | BH=Run_SalesLogPCA CK-7 prep

## Output summary columns

Output CSV shows only what changed — no Y/N Ran columns, no done/skipped flags, no input echo. Run_Analysis rows add Customer First/Last Name / Loan ID / Agent / Second Agent / Address / Apt/Suite/Unit / City / State / Customer Zip Code / Address Match / Address Fix / Email / Product Check / Email Check / Contract Status / Contract Status Check / Effective Date / Payment Date / First Pmt Check / Coverage / Product Name / Odometer / Vehicle Odometer / Mileage Match / VIN / VIN Check / Total Cost / Cost Match / Waived Down Payment / Monthly Price. Optional columns appear only when at least one row has a value.

**Card_Result values:** CC set | Already CC | Monthly Invoice set | Already Monthly Invoice | No CC on file | Skipped | Error
