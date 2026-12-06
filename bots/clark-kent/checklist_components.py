"""Before-Sales Clean Deal Checklist — 9 components (SALES CHECKLIST.pdf).

Shared by analysis_findings email/tally and the desk guide docx builder.
"""
from __future__ import annotations

from typing import Any

CHECKLIST_ITEMS: list[dict[str, Any]] = [
    {
        "n": "1",
        "key": "product",
        "title": "PRODUCT / COVERAGE",
        "email_header": "Incorrect Product",  # renamed 10/22 to match the email
        "email_description": (
            "Policy had a VIN and qualified for PC2 VSC and was sold as a M2M."
        ),
        "how": (
            "When you have the correct VIN on the quote, you should be selling the PrivateCompany2 VSC "
            "version of the policy. Before you hit Sell, confirm the product family and coverage "
            "name match what you sold on the call — plan name and tier must be exact."
        ),
        "good": (
            "PrivateCompany2 VSC with the right coverage tier for the vehicle you verified. "
            "No wrong plan, no wrong product."
        ),
        "ex": "PrivateCompany2 VSC — Autoplan 2 48 Month (Carlos Figueroa).",
        "fix_needed": (
            "Confirm PrivateCompany2 VSC product and coverage tier match what was sold on the call"
        ),
    },
    {
        "n": "2",
        "key": "vin",
        "title": "VIN",
        "email_header": "Missing Vin",
        "email_description": "VIN missing, blank or unverified.",
        "how": (
            "Enter the customer's VIN on the quote and confirm all 17 characters are on file. "
            "Verify with a trusted VIN decoder (NHTSA: vpic.nhtsa.dot.gov/decoder/)."
        ),
        "good": "Full VIN on file and decoder-validated. Stop if blank, partial, or decode mismatch.",
        "ex": "VIN on file, decoder check good.",
        "fix_needed": "Add or verify VIN on the vehicle record",
    },
    {
        "n": "3",
        "key": "fin_months",
        "title": "FINANCING MONTHS (36 OR 48)",
        "email_header": "Wrong Financing Term",
        "how": (
            "Before you hit Sell, check the term months on the coverage line. "
            "Wrong financing terms alter price and delay funding."
        ),
        "good": "Term matches what you sold (36 or 48). Confirm before Sell.",
        "ex": "Autoplan 2 48 Month — 48 months confirmed before Sell.",
        "fix_needed": "Set Term to 36 or 48 to match Coverage",
    },
    {
        "n": "4",
        "key": "email",
        "title": "EMAIL — VALIDATE → GREEN",
        "email_header": "Invalid Email",
        "email_description": (
            "The Mailbox does not exist, and was not verified at time of sale."
        ),
        "how": (
            "Click the customer's email in CRM, hit Validate, and wait for green. "
            "Do not assume the address is good."
        ),
        "good": "Validate shows green. Email Check is clear.",
        "ex": "customer@example.com — click email → Validate → green.",
        "fix_needed": "Correct customer email — click email → Validate → green",
    },
    {
        "n": "5",
        "key": "address",
        "title": "ADDRESS",
        "email_header": "Invalid Address",
        "email_description": (
            "There is a possible issue with the address that needs double checking."
        ),
        "how": (
            "Confirm Address Match, spelling on street/city/unit, and ZIP belongs to that city."
        ),
        "good": "Address Match = True. No Address Fix flag. City and ZIP agree.",
        "ex": "133 Hammond Ave #9, Passaic, NJ — Address Match True.",
        "fix_needed": "Please double-check address — spelling, ZIP/city, and unit",
        "caution_rules": ["SPELLING CORRECT", "ZIP MATCHES CITY", "ASK FOR UNIT / APT #"],
    },
    {
        "n": "6",
        "key": "first_pmt",
        "title": "FIRST PAYMENT ALIGNMENT",
        "email_header": "Incorrect First Payment Date",
        "email_description": (
            "First payment day does not align with Effective date."
        ),
        "how": (
            "Compare Effective Date and First Payment Date. Day-of-month must match at sale."
        ),
        "good": "Payment Date = True. First pay same calendar day as effective (next month).",
        "ex": "Effective 9/8/2026 → First pay 10/8/2026 — Payment Date True.",
        "fix_needed": "Align First Payment Date with Effective Date day-of-month",
    },
    {
        "n": "7",
        "key": "recording",
        "title": "RECORDING",
        "email_header": "Missing Recap",
        "email_description": (
            "The recap was not done properly by using the Recap button at end of sale."
        ),
        "how": (
            "Confirm Recap was pressed at sale. Check Recording Check in Analysis. "
            "Alternate phones go in Phone Number 2."
        ),
        "good": "Recap at sale. Recording Check = Matched (not Missing).",
        "ex": "Recording Matched — 636s @ 2026-09-08 08:20:35.",
        "fix_needed": "Verify call recording in PrivateCompany7 — Recap must be pressed at sale",
    },
    {
        "n": "8",
        "key": "payment",
        "title": "PAYMENT METHOD",
        "email_header": "Payment Source Issue",
        "how": (
            "Confirm card on file and payment type. If CC Good is set, do not override the card. "
            "Never use ACH Savings on a card deal."
        ),
        "good": "CC Good (or valid card). NO ACH SAVINGS. DO NOT OVERRIDE CARD.",
        "ex": "CC - Good (Visa ….9142) — no ACH flags, card not overridden.",
        "fix_needed": "Fix payment source — card on file, NO ACH SAVINGS, DO NOT OVERRIDE CARD",
        "caution_rules": ["NO ACH SAVINGS", "DO NOT OVERRIDE CARD"],
    },
    {
        "n": "9",
        "key": "pricing",
        "title": "PRICING",
        "email_header": "Invalid Price",
        # v1.8.243 (Owner 11/04): list what Invalid Price looks for, under the heading
        "email_description": (
            "Monthly finance payment over the cap limited price (or in the thousands), total cost over the cap limited price, "
            "full down payment waived, or 15% or more of the down payment waived."
        ),
        "how": (
            "Premium and finance payment must match what was sold on the call for the coverage "
            "and term selected."
        ),
        "good": "Finance payment aligns with quoted premium for coverage and term.",
        "ex": "Monthly payment matches TotalCost × term rules for the plan sold.",
        "fix_needed": "Verify premium matches coverage and term sold on the call",
    },
    {
        "n": "10",
        "key": "mileage",
        "title": "MILEAGE / ODOMETER",
        "email_header": "Mileage Ends in 000",
        "email_description": (
            "Odometer ends in three or more zeroes - most likely not the exact mileage on file."
        ),
        "how": (
            "Enter the exact odometer reading for the vehicle, not a rounded number."
        ),
        "good": "Exact odometer on file (84,324), not a rounded figure (84,000).",
        "ex": "84,324 - exact reading. 84,000 would be flagged.",
        "fix_needed": "Confirm odometer - mileage ends in three or more zeroes",
    },
]

CHECKLIST_COMPONENTS = CHECKLIST_ITEMS
CHECKLIST_KEYS: tuple[str, ...] = tuple(c["key"] for c in CHECKLIST_COMPONENTS)
CHECKLIST_BY_KEY: dict[str, dict[str, Any]] = {c["key"]: c for c in CHECKLIST_COMPONENTS}

# Email tables show 8 renamed columns (mileage added 10/22); fin_months + payment stay scanned but hidden.
CHECKLIST_EMAIL_COMPONENTS: tuple[str, ...] = (
    "product",
    "vin",
    "recording",
    "email",
    "address",
    "first_pmt",
    "mileage",
    "pricing",
)

CHECKLIST_EMAIL_HEADERS: tuple[str, ...] = tuple(
    CHECKLIST_BY_KEY[k]["email_header"] for k in CHECKLIST_EMAIL_COMPONENTS
)

# Team table + Agent Tally columns (10/22): (header, stats key, color group).
# "product_correct" is counted in analysis_findings.collect_findings; the rest are checklist keys.
TEAM_TABLE_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("Correct Product", "product_correct", ""),
    ("Incorrect Product", "product", ""),
    ("Invalid Price", "pricing", "red"),
    ("Missing Recap", "recording", "red"),
    ("Incorrect First Payment Date", "first_pmt", "red"),
    ("Invalid Email", "email", "orange"),
    ("Invalid Address", "address", "orange"),
    ("Mileage Ends in 000", "mileage", "yellow"),
)
TEAM_TABLE_GROUP_BY_HEADER: dict[str, str] = {h: g for h, _k, g in TEAM_TABLE_COLUMNS}
# "Checklist failures by type" descriptions for rows that are not a single checklist item.
TEAM_TABLE_DESCRIPTIONS: dict[str, str] = {
    "Correct Product": (
        "PrivateCompany2 VSC or a traditional plan with a VIN on file, M2M with a pending VIN, "
        "or a non-vehicle plan (Home, Electronics, Autoplan 5, Addon1)."
    ),
    "Incorrect Product": (
        "Policy had a VIN on file and was sold as a M2M plan instead of PrivateCompany2 VSC "
        "or a traditional plan."
    ),
}

CHECKLIST_TABLE_HEADERS: tuple[str, ...] = (
    "Team",
    "Sales",
) + tuple(h for h, _k, _g in TEAM_TABLE_COLUMNS)

CHECKLIST_AGENT_TALLY_HEADERS: tuple[str, ...] = (
    "Team",
    "Agent Code",
    "Sales",
) + tuple(h for h, _k, _g in TEAM_TABLE_COLUMNS)


def checklist_email_components() -> list[dict[str, Any]]:
    """Checklist component dicts in email column order (7 visible types)."""
    return [CHECKLIST_BY_KEY[k] for k in CHECKLIST_EMAIL_COMPONENTS]


LABEL_TO_COMPONENT: dict[str, str] = {
    "Product wrong": "product",
    "Addon1 loan": "product",
    "Autoplan 5 not eligible": "product",  # v1.8.242
    "Missing VIN": "vin",
    "VIN Needs to Be Verified": "vin",
    "Finance Months Incorrect": "fin_months",
    "Invalid email": "email",
    "Address wrong": "address",
    "First pmt 2+ days off": "first_pmt",
    "Missing recording": "recording",
    "Wrong ACH": "payment",
    "Incomplete ACH": "payment",
    "No payment method": "payment",
    "ACH overrode CC": "payment",
    "Invalid price": "pricing",
    "Full down payment waived": "pricing",  # v1.8.243 (Owner 11/04)
    "Down payment waived 15% or more": "pricing",  # v1.8.243 (Owner 11/04)
    "Mileage ends in zeroes": "mileage",
}

PAYMENT_SOURCE_ISSUE_LABELS: tuple[str, ...] = (
    "Wrong ACH",
    "Incomplete ACH",
    "No payment method",
    "ACH overrode CC",
)


def failed_component_keys(labels: list[str]) -> list[str]:
    """Unique checklist keys that failed, in checklist order."""
    seen: set[str] = set()
    out: list[str] = []
    for comp in CHECKLIST_COMPONENTS:
        key = comp["key"]
        for label in labels:
            if LABEL_TO_COMPONENT.get(label) == key and key not in seen:
                seen.add(key)
                out.append(key)
                break
    return out


def failed_component_titles(keys: list[str]) -> str:
    titles: list[str] = []
    for comp in CHECKLIST_COMPONENTS:
        if comp["key"] in keys:
            titles.append(comp["email_header"])
    return ", ".join(titles)


def default_fix_for_keys(keys: list[str]) -> str:
    lines: list[str] = []
    for comp in CHECKLIST_COMPONENTS:
        if comp["key"] in keys:
            text = str(comp.get("fix_needed") or "").strip()
            if text and text not in lines:
                lines.append(text)
    return "\n".join(lines)
