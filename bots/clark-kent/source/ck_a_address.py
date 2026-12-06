"""CK-A-08 billing address validation — read-only rules on policy Details."""
from __future__ import annotations

import json
import re
from typing import Any, Callable
from urllib.request import urlopen

UNIT_TOKEN_RE = re.compile(
    r"\b(?:apt|apartment|unit|ste|suite|#|lot|bldg|building)\b",
    re.IGNORECASE,
)

ADDRESS_MATCH_DOUBLE_CHECK = "Double check"
ADDRESS_FIX_PREFIX = "Please double-check address — "
UNIT_CHECK_PREFIX = "Double-check: "

READ_ADDRESS_JS = """
function norm(s) {
  return (s || '').replace(/\\u00a0/g, ' ').replace(/\\s+/g, ' ').trim();
}
function readEl(el) {
  if (!el) return '';
  if ('value' in el && el.value) return norm(el.value);
  return norm(el.innerText || el.textContent);
}
const root = document.getElementById('ctl00_ContentPlaceHolder1_DetailsFormView') || document.body;
const byId = {};
const interesting = /Address|Billing|City|State|Postal|Zip/i;
root.querySelectorAll('[id]').forEach(function(el) {
  if (!interesting.test(el.id)) return;
  byId[el.id] = readEl(el);
});
return {
  address1: readEl(document.getElementById('ctl00_ContentPlaceHolder1_DetailsFormView_lblAddress1')),
  address2: readEl(document.getElementById('ctl00_ContentPlaceHolder1_DetailsFormView_lblAddress2')),
  city_state_zip: readEl(document.getElementById('ctl00_ContentPlaceHolder1_DetailsFormView_lblCityStateZip')),
  by_id: byId,
};
"""


def normalize_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace("\u00a0", " ")).strip()


def normalize_key(value: Any) -> str:
    return normalize_text(value).lower()


# USPS-style city word abbreviations — ST CLAIR vs Saint Clair, Ft Worth vs Fort Worth.
_CITY_WORD_CANON: dict[str, str] = {
    "st": "saint",
    "ste": "sainte",
    "saint": "saint",
    "sainte": "sainte",
    "ft": "fort",
    "fort": "fort",
    "mt": "mount",
    "mount": "mount",
    "pt": "point",
    "point": "point",
    "port": "port",
    "n": "north",
    "north": "north",
    "s": "south",
    "south": "south",
    "e": "east",
    "east": "east",
    "w": "west",
    "west": "west",
}


def normalize_city_key(city: str) -> str:
    """Normalize city for compare — lowercase, expand St/Ft/Mt-style abbreviations."""
    text = normalize_key(city)
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    words = re.sub(r"\s+", " ", text).strip().split()
    return " ".join(_CITY_WORD_CANON.get(word, word) for word in words)


def cities_equivalent(city_a: str, city_b: str) -> bool:
    a = normalize_city_key(city_a)
    b = normalize_city_key(city_b)
    return bool(a and b and a == b)


def only_digits(value: Any) -> str:
    return re.sub(r"\D", "", str(value or ""))


def normalize_postal(value: str) -> str:
    """Return 5-digit ZIP from ZIP or ZIP+4 (e.g. 12345-6789 → 12345)."""
    digits = only_digits(value)
    return digits[:5] if len(digits) >= 5 else ""


_POSTAL_TAIL_RE = re.compile(r"(\d{5})(?:-\d{4})?\s*$")


def lookup_city_from_zip(zip_code: str) -> str:
    z = only_digits(zip_code)[:5]
    if len(z) != 5:
        return ""
    try:
        with urlopen(f"https://api.zippopotam.us/us/{z}", timeout=6) as resp:
            data = json.load(resp)
        places = data.get("places") or []
        if places:
            return normalize_text(places[0].get("place name"))
    except Exception:
        pass
    return ""


def cities_for_zip(zip_code: str) -> list[str]:
    z = only_digits(zip_code)[:5]
    if len(z) != 5:
        return []
    try:
        with urlopen(f"https://api.zippopotam.us/us/{z}", timeout=6) as resp:
            data = json.load(resp)
        return [
            normalize_text(p.get("place name"))
            for p in (data.get("places") or [])
            if normalize_text(p.get("place name"))
        ]
    except Exception:
        return []


def city_matches_zip(city: str, zip_code: str) -> tuple[bool, str]:
    live_city = normalize_city_key(city)
    if not live_city:
        return False, ""
    options = cities_for_zip(zip_code)
    if not options:
        return True, ""
    for option in options:
        if live_city == normalize_city_key(option):
            return True, option
    primary = lookup_city_from_zip(zip_code)
    return False, primary


def has_unit_token(text: str) -> bool:
    return bool(UNIT_TOKEN_RE.search(normalize_text(text)))


_UNIT_VALUE_RE = re.compile(
    r"(?:\b(?:apt|apartment|unit|ste|suite|lot|bldg|building)\b\.?|#)"
    r"\s*[-:]?\s*([a-z0-9][a-z0-9-]*)",
    re.IGNORECASE,
)


def unit_identifier(text: str) -> str:
    """Comparable unit identifier (Apt 02 / #02 -> 2; Suite B -> B)."""
    match = _UNIT_VALUE_RE.search(normalize_text(text))
    if not match:
        return ""
    value = re.sub(r"[^a-z0-9]", "", match.group(1).casefold())
    value = re.sub(r"^0+(?=[1-9])", "", value)
    if value.isdigit():
        value = str(int(value))
    return value.upper()


def explicit_unit_identifier(text: str) -> str:
    """Normalize a value from a dedicated Apt/Suite/Unit field."""
    parsed = unit_identifier(text)
    if parsed:
        return parsed
    value = normalize_text(text)
    if not value or len(value) > 16 or "," in value:
        return ""
    compact = re.sub(r"[^a-z0-9]", "", value.casefold())
    if not compact or compact in {"na", "none", "unknown"}:
        return ""
    compact = re.sub(r"^0+(?=[1-9])", "", compact)
    return compact.upper()


_STREET_TYPE_RE = re.compile(
    r"\b(?:street|st|avenue|ave|av|road|rd|boulevard|blvd|drive|dr|lane|ln|court|ct|"
    r"circle|cir|way|place|pl|terrace|ter|highway|hwy|parkway|pkwy)\b\.?",
    re.IGNORECASE,
)

# USPS-style directionals — East/E, North/N, etc. are equivalent for spelling compare.
_DIRECTIONAL_CANON: dict[str, str] = {
    "n": "n",
    "north": "n",
    "s": "s",
    "south": "s",
    "e": "e",
    "east": "e",
    "w": "w",
    "west": "w",
    "ne": "ne",
    "northeast": "ne",
    "nw": "nw",
    "northwest": "nw",
    "se": "se",
    "southeast": "se",
    "sw": "sw",
    "southwest": "sw",
}

# USPS-style geographic street-name abbreviations — Vly/Valley, Hts/Heights, etc.
_STREET_FEATURE_CANON: dict[str, str] = {
    "vly": "valley",
    "valley": "valley",
    "hts": "heights",
    "heights": "heights",
    "crk": "creek",
    "creek": "creek",
    "lk": "lake",
    "lake": "lake",
    "mt": "mount",
    "mount": "mount",
    "pt": "point",
    "point": "point",
    "jct": "junction",
    "junction": "junction",
    "grv": "grove",
    "grove": "grove",
    "spr": "spring",
    "spring": "spring",
    "vlg": "village",
    "village": "village",
    "fld": "field",
    "field": "field",
    "mdw": "meadow",
    "meadow": "meadow",
    "rnch": "ranch",
    "ranch": "ranch",
}


def _normalize_ordinal_word(word: str) -> str:
    match = re.fullmatch(r"(\d+)(?:st|nd|rd|th)", word, re.IGNORECASE)
    if match:
        return match.group(1)
    return word


def _canon_street_word(word: str) -> str:
    if word.isdigit():
        return word
    word = _normalize_ordinal_word(word)
    word = _DIRECTIONAL_CANON.get(word, word)
    return _STREET_FEATURE_CANON.get(word, word)


_UNIT_SUFFIX_RE = re.compile(
    r"\s+(?:(?:\d+[a-zA-Z]?\s+)?(?:apt|apartment|unit|ste|suite|lot|bldg|building)\b\.?|#)\s*[\w-]*$",
    re.IGNORECASE,
)
_TRAILING_UNIT_TOKEN_RE = re.compile(
    r"\s+[a-zA-Z]\d+[a-zA-Z0-9]*\s*$",
)


def street_line_for_spelling_compare(value: str) -> str:
    """Drop unit tokens from line 1 — CRM often has '6214 Robinson St apt 2' on one line."""
    text = _UNIT_SUFFIX_RE.sub("", normalize_text(value)).strip()
    return _TRAILING_UNIT_TOKEN_RE.sub("", text).strip()


def street_name_core(value: str) -> str:
    """Normalize street for spelling compare — drop type suffixes, keep words/digits."""
    text = normalize_key(street_line_for_spelling_compare(value))
    text = _STREET_TYPE_RE.sub(" ", text)
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    words = re.sub(r"\s+", " ", text).strip().split()
    return " ".join(_canon_street_word(w) for w in words)


def street_number(value: str) -> str:
    text = street_line_for_spelling_compare(value)
    match = re.match(r"^\s*(\d+[a-z]?(?:-\d+[a-z]?)?)\b", text, re.IGNORECASE)
    return match.group(1).casefold() if match else ""


def street_without_number(value: str) -> str:
    core = street_name_core(value)
    words = core.split()
    if words and re.fullmatch(r"\d+[a-z]?(?:-\d+[a-z]?)?", words[0]):
        words = words[1:]
    return " ".join(words)


def _street_name_compact(name: str) -> str:
    """Drop spaces so Cross Wind and Crosswind compare equal."""
    return re.sub(r"\s+", "", name)


def streets_equivalent(left: str, right: str) -> bool:
    left_name = street_without_number(left)
    right_name = street_without_number(right)
    if not (left_name and right_name):
        return False
    if left_name == right_name:
        return True
    return _street_name_compact(left_name) == _street_name_compact(right_name)


def street_spelling_mismatch(
    live_street: str, standardized_street: str
) -> tuple[str, str] | None:
    """Return a likely misspelled token compared with a standardized street."""
    live_core = street_name_core(live_street)
    standard_core = street_name_core(standardized_street)
    if not live_core or not standard_core:
        return None
    if live_core == standard_core:
        return None
    if streets_equivalent(live_street, standardized_street):
        return None
    live_words = live_core.split()
    standard_words = standard_core.split()
    # Same token count: pair by position (HANDCOCK vs Hancock).
    if len(live_words) == len(standard_words):
        for lw, sw in zip(live_words, standard_words):
            if lw != sw and not lw.isdigit() and not sw.isdigit():
                return lw.upper() if lw.isalpha() else lw, sw.title() if sw.isalpha() else sw
        return live_street.strip(), standardized_street.strip()
    # Different length: find a live word absent from the standard form.
    standard_set = set(standard_words)
    for lw in live_words:
        if lw.isdigit() or lw in standard_set:
            continue
        # Closest standardized word by shared prefix length (HANDCOCK/hancock).
        best = ""
        best_score = 0
        for sw in standard_words:
            if sw.isdigit():
                continue
            score = 0
            for a, b in zip(lw, sw):
                if a != b:
                    break
                score += 1
            if score > best_score and score >= 3:
                best_score = score
                best = sw
        if best:
            return lw.upper() if lw.isalpha() else lw, best.title() if best.isalpha() else best
    return live_street.strip(), standardized_street.strip()


def format_address_user_finding(text: str) -> str:
    """Soften address findings — advisory double-check, not a definitive accusation."""
    value = normalize_text(text)
    if not value:
        return ""
    value = re.sub(
        r"\bdoes not match\b",
        "may not match — please double-check",
        value,
        flags=re.IGNORECASE,
    )
    value = re.sub(
        r"\bnot confirmed by\b(.+)$",
        r"may differ — please double-check (\1)",
        value,
        flags=re.IGNORECASE,
    )
    return value.strip()


def format_address_user_fix(text: str) -> str:
    """Prefix actionable address notes with a please-double-check disclaimer."""
    value = normalize_text(text)
    if not value:
        return ""
    prefix_key = ADDRESS_FIX_PREFIX.strip().lower()
    if value.lower().startswith(prefix_key):
        return value
    return f"{ADDRESS_FIX_PREFIX}{format_address_user_finding(value)}"


def format_address_unit_check(text: str) -> str:
    value = normalize_text(text)
    if not value:
        return ""
    if value.startswith(UNIT_CHECK_PREFIX):
        return value
    if value.startswith(("Missing —", "Mismatch —")):
        return f"{UNIT_CHECK_PREFIX}{value}"
    return value


def finalize_address_match_fields(verdict: dict[str, Any]) -> dict[str, Any]:
    """Set Address_Match True/Double check and Address_Fix when review is needed."""
    out = dict(verdict)
    result = str(out.get("Address_Result") or "").strip()
    finding = str(out.get("Address_Finding") or "").strip()
    wrong = str(out.get("Address_Wrong") or "").strip()
    correct = str(out.get("Address_Correct") or "").strip()

    if result == "OK":
        out["Address_Match"] = "True"
        out["Address_Fix"] = ""
    elif result == "Incorrect":
        out["Address_Match"] = ADDRESS_MATCH_DOUBLE_CHECK
        existing_fix = str(out.get("Address_Fix") or "").strip()
        if existing_fix:
            out["Address_Fix"] = format_address_user_fix(existing_fix)
        else:
            fix_parts: list[str] = []
            if finding:
                fix_parts.append(format_address_user_finding(finding))
            if wrong and correct:
                fix_parts.append(f"{wrong} → {correct}")
            combined = " — ".join(part for part in fix_parts if part)
            out["Address_Fix"] = format_address_user_fix(combined) if combined else ""
        if finding:
            out["Address_Finding"] = "; ".join(
                format_address_user_finding(part.strip())
                for part in finding.split(";")
                if part.strip()
            )
    else:
        out["Address_Match"] = ""
        out["Address_Fix"] = ""

    unit_check = str(out.get("Address_Unit_Check") or "").strip()
    if unit_check:
        out["Address_Unit_Check"] = format_address_unit_check(unit_check)

    verification = str(out.get("Address_Verification") or "").strip()
    if (
        verification
        and result == "Incorrect"
        and not verification.lower().startswith("confirmed")
        and "please double-check" not in verification.lower()
    ):
        out["Address_Verification"] = f"{verification} — please double-check"

    return out


def read_address_fields(driver) -> dict[str, Any]:
    return driver.execute_script(READ_ADDRESS_JS) or {}


def _parse_state_postal_tail(tail_text: str) -> tuple[str, str, str]:
    """Parse 'ST 66202' or 'ST 66202-3086' from the last comma segment or line tail."""
    tail = tail_text.strip()
    if not tail:
        return "", "", ""
    match = _POSTAL_TAIL_RE.search(tail)
    if match:
        postal = normalize_postal(match.group(1))
        before = tail[: match.start()].strip()
        state_tokens = before.split()
        state = state_tokens[-1].upper() if state_tokens and len(state_tokens[-1]) <= 3 else ""
        city_part = " ".join(state_tokens[:-1]) if state else before
        return city_part, state, postal
    tokens = tail.split()
    if len(tokens) >= 2 and tokens[-1].isdigit() and len(tokens[-1]) == 5:
        return "", tokens[-2].upper(), tokens[-1]
    if len(tokens) == 1 and len(tokens[0]) <= 3:
        return "", tokens[0].upper(), ""
    return "", "", ""


def _parse_city_state_zip(blob: str) -> tuple[str, str, str]:
    text = normalize_text(blob)
    if not text:
        return "", "", ""
    parts = [p.strip() for p in text.split(",") if p.strip()]
    if len(parts) >= 2:
        city = parts[0]
        tail_city, state, postal = _parse_state_postal_tail(parts[-1])
        if tail_city and not city:
            city = tail_city
        elif tail_city and city:
            city = f"{city}, {tail_city}".strip(", ")
        return city, state, postal
    tail = text.split()
    if len(tail) >= 3:
        match = _POSTAL_TAIL_RE.search(text)
        if match:
            postal = normalize_postal(match.group(1))
            before = text[: match.start()].strip()
            before_tokens = before.split()
            if len(before_tokens) >= 2 and len(before_tokens[-1]) <= 3:
                return " ".join(before_tokens[:-1]), before_tokens[-1].upper(), postal
            return before, "", postal
        if tail[-1].isdigit() and len(tail[-1]) == 5:
            return " ".join(tail[:-2]), tail[-2].upper(), tail[-1]
    return text, "", ""


def parse_live_address(raw: dict[str, Any]) -> dict[str, str]:
    address1 = normalize_text(raw.get("address1"))
    address2 = normalize_text(raw.get("address2"))
    city_state_zip = normalize_text(raw.get("city_state_zip"))
    by_id = raw.get("by_id") or {}

    street = address1
    city = ""
    state = ""
    postal = ""

    if city_state_zip:
        city, state, postal = _parse_city_state_zip(city_state_zip)
    else:
        csz = normalize_text(by_id.get("ctl00_ContentPlaceHolder1_DetailsFormView_lblCityStateZip"))
        if csz:
            city, state, postal = _parse_city_state_zip(csz)

    for el_id, text in by_id.items():
        low = el_id.lower()
        val = normalize_text(text)
        if not val:
            continue
        if el_id.endswith("lblCityStateZip"):
            if not city:
                city, state, postal = _parse_city_state_zip(val)
        elif low.endswith("txtstate") and len(val) <= 3:
            state = state or val.upper()
        elif "city" in low and "state" not in low and "zip" not in low:
            city = city or val
        elif "postal" in low or (low.endswith("txtzip") or "zipcode" in low):
            postal = postal or normalize_postal(val)

    if address2 and not city:
        city, st2, zip2 = _parse_city_state_zip(address2)
        state = state or st2
        postal = postal or zip2

    live_blob = normalize_text(
        ", ".join(
            x
            for x in (
                street,
                address2 if address2 and address2 not in street else "",
                f"{city}, {state} {postal}".strip(", "),
            )
            if x
        )
    )
    return {
        "street": street,
        "address_line2": address2,
        "city": city,
        "state": state,
        "postal_code": postal,
        "live_blob": live_blob,
        "raw_by_id": by_id,
    }


def export_address_from_row(row: dict[str, Any]) -> dict[str, str]:
    def pick(*keys: str) -> str:
        for key in keys:
            val = row.get(key)
            if val is not None and normalize_text(val):
                return normalize_text(val)
        return ""

    street = pick("BillingStreet", "Address", "address")
    apt = pick("Apt/Suite/Unit", "Apt/Suit/Unit", "Apt")
    city = pick("BillingCity", "City")
    state = pick("BillingState", "State")
    postal = normalize_postal(pick("BillingPostalCode", "Customer Zip Code", "Zip"))
    street_full = normalize_text(f"{street} {apt}".strip()) if apt else street
    return {
        "street": street,
        "street_with_apt": street_full,
        "apt": apt,
        "city": city,
        "state": state.upper(),
        "postal_code": postal,
    }


def evaluate_address(
    export: dict[str, str],
    live: dict[str, str],
    *,
    apt_hint: str = "",
) -> dict[str, Any]:
    findings: list[str] = []
    details: list[str] = []
    fixes: list[str] = []

    exp_street = export.get("street") or ""
    exp_apt = normalize_text(apt_hint or export.get("apt") or "")
    exp_city = export.get("city") or ""
    exp_state = export.get("state") or ""
    exp_zip = export.get("postal_code") or ""

    live_street = live.get("street") or ""
    live_city = live.get("city") or ""
    live_state = live.get("state") or ""
    live_zip = live.get("postal_code") or ""
    live_blob = live.get("live_blob") or ""

    if not all([live_street or live.get("address_line2"), live_city, live_state, live_zip]):
        if not live_street and not live.get("address_line2"):
            findings.append("Incomplete billing address")
            details.append("live street missing")
        if not live_city:
            findings.append("Incomplete billing address")
            details.append("live city missing")
        if not live_state:
            findings.append("Incomplete billing address")
            details.append("live state missing")
        if not live_zip:
            findings.append("Incomplete billing address")
            details.append("live zip missing")

    export_unit = unit_identifier(
        " ".join((exp_apt, export.get("street_with_apt") or "", exp_street))
    ) or explicit_unit_identifier(exp_apt)
    live_line2 = live.get("address_line2") or ""
    live_unit = unit_identifier(
        " ".join((live.get("address_line2") or "", live_street, live_blob))
    )
    line2_key = normalize_key(live_line2)
    if (
        not live_unit
        and live_line2
        and not any(
            normalize_key(value) and normalize_key(value) in line2_key
            for value in (live_city, live_state, live_zip)
        )
    ):
        live_unit = explicit_unit_identifier(live_line2)
    unit_check = ""
    if export_unit and not live_unit:
        findings.append("Missing apartment or suite number")
        details.append(f"sale export unit {export_unit}; live CRM has no unit")
        fixes.append(f"Missing unit — add {export_unit}")
        unit_check = f"Missing — export has {export_unit}"
    elif export_unit and live_unit and export_unit != live_unit:
        findings.append("Apartment or suite number does not match sale export")
        details.append(f"live CRM unit {live_unit}; sale export unit {export_unit}")
        fixes.append(f"Unit mismatch — CRM {live_unit} → Export {export_unit}")
        unit_check = f"Mismatch — CRM {live_unit}; export {export_unit}"
    elif export_unit and live_unit:
        unit_check = f"Match — {live_unit}"
    elif live_unit:
        unit_check = f"Present — {live_unit}"

    exp_number = street_number(exp_street)
    live_number = street_number(live_street)
    if exp_number and live_number and exp_number != live_number:
        findings.append("House number does not match sale export")
        details.append(f"live CRM {live_number}; sale export {exp_number}")
        fixes.append(f"House number — CRM {live_number} → Export {exp_number}")

    if exp_street and live_street and not streets_equivalent(exp_street, live_street):
        findings.append("Street does not match sale export")
        details.append(f"live CRM '{live_street}'; sale export '{exp_street}'")
        fixes.append(f"Street — CRM {live_street} → Export {exp_street}")

    if exp_city and live_city and not cities_equivalent(exp_city, live_city):
        findings.append("City does not match sale export")
        details.append(f"live CRM '{live_city}'; sale export '{exp_city}'")
        fixes.append(f"City — CRM {live_city} → Export {exp_city}")

    if exp_state and live_state and exp_state.upper() != live_state.upper():
        findings.append("State does not match sale export")
        details.append(f"live CRM {live_state}; sale export {exp_state}")
        fixes.append(f"State — CRM {live_state} → Export {exp_state}")

    if exp_zip and live_zip and normalize_postal(exp_zip) != normalize_postal(live_zip):
        findings.append("ZIP does not match sale export")
        details.append(f"live CRM {live_zip}; sale export {exp_zip}")
        fixes.append(f"ZIP — CRM {live_zip} → Export {exp_zip}")

    unique_findings = list(dict.fromkeys(findings))
    result = "OK" if not unique_findings else "Incorrect"
    if not live_blob and not any(export.values()):
        result = "N/A"

    return finalize_address_match_fields(
        {
            "Address_Live": live_blob,
            "Address_Export": normalize_text(
                ", ".join(
                    x
                    for x in (
                        export.get("street_with_apt") or exp_street,
                        exp_city,
                        f"{exp_state} {exp_zip}".strip(),
                    )
                    if x
                )
            ),
            "Address_Result": result,
            "Address_Finding": "; ".join(unique_findings),
            "Address_Detail": "; ".join(details),
            "Address_Fix": "; ".join(dict.fromkeys(fixes)),
            "Address_Unit_Check": unit_check,
            "live_parsed": live,
            "export_parsed": export,
        }
    )


def _provider_component_mismatches(
    live: dict[str, str],
    provider: dict[str, Any],
) -> dict[str, tuple[str, str]]:
    if provider.get("status") != "ok":
        return {}
    mismatches: dict[str, tuple[str, str]] = {}
    live_street = live.get("street") or ""
    provider_street = " ".join(
        value
        for value in (
            normalize_text(provider.get("housenumber")),
            normalize_text(provider.get("street")),
        )
        if value
    ) or normalize_text(provider.get("street"))
    live_number = street_number(live_street)
    provider_number = street_number(provider_street)
    if live_number and provider_number and live_number != provider_number:
        mismatches["house number"] = (live_number, provider_number)
    if live_street and provider_street and not streets_equivalent(
        live_street, provider_street
    ):
        mismatches["street"] = (live_street, provider_street)
    live_city = live.get("city") or ""
    provider_city = normalize_text(provider.get("city"))
    if live_city and provider_city and not cities_equivalent(live_city, provider_city):
        mismatches["city"] = (live_city, provider_city)
    live_state = (live.get("state") or "").upper()
    provider_state = normalize_text(provider.get("state")).upper()
    if live_state and provider_state and live_state != provider_state:
        mismatches["state"] = (live_state, provider_state)
    live_zip = normalize_postal(live.get("postal_code") or "")
    provider_zip = normalize_postal(str(provider.get("postal_code") or ""))
    if live_zip and provider_zip and live_zip != provider_zip:
        mismatches["ZIP"] = (live_zip, provider_zip)
    return mismatches


def _external_mismatch_messages(
    component: str,
    live_value: str,
    provider_value: str,
    provider_label: str,
) -> tuple[str, str]:
    """Actionable finding + fix when Geoapify and Census both disagree with CRM."""
    label = "ZIP" if component == "ZIP" else component.title()
    finding = (
        f"{label} may differ — please double-check ({provider_label}): "
        f"CRM {live_value} vs provider {provider_value}"
    )
    fix = f"{label} — CRM {live_value} vs provider {provider_value}"
    return finding, fix


def _external_verification_status(
    live: dict[str, str],
    evidence: dict[str, Any],
) -> tuple[str, list[str], str, dict[str, tuple[str, str]]]:
    """Return (status, confirmed components, provider label, CRM vs provider pairs)."""
    from ck_a_address_verify import GEO_CONFIDENCE_ACCEPT

    geo = evidence.get("geoapify") or {}
    census = evidence.get("census") or {}
    geo_mismatch = _provider_component_mismatches(live, geo)
    census_mismatch = _provider_component_mismatches(live, census)
    geo_ok = (
        geo.get("status") == "ok"
        and float(geo.get("confidence") or 0) >= GEO_CONFIDENCE_ACCEPT
    )
    census_ok = census.get("status") == "ok"

    # Postal-city aliases are common (for example Overland Park / Shawnee
    # Mission). Never turn agreement between two canonicalizers into a city
    # failure. City differences are only actionable when sale export vs CRM
    # already differs in the local checks.
    confirmed_wrong = sorted(
        component
        for component in set(geo_mismatch).intersection(census_mismatch)
        if component != "city"
    )
    confirmed_details = {
        component: geo_mismatch[component]
        for component in confirmed_wrong
        if component in geo_mismatch
    }
    if confirmed_wrong:
        return "Incorrect", confirmed_wrong, "Geoapify + Census", confirmed_details
    if census_ok and not census_mismatch:
        return "Confirmed", [], "Census", {}
    if geo_ok and not geo_mismatch:
        return "Confirmed", [], "Geoapify", {}
    return "Not confirmed", [], "Geoapify / Census", {}


def evaluate_address_with_verifiers(
    export: dict[str, str],
    live: dict[str, str],
    *,
    apt_hint: str = "",
    log_fn: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Local sale/CRM checks, then Geoapify with a Census second opinion."""
    from ck_a_address_verify import (
        building_may_require_unit,
        external_address_evidence,
    )

    verdict = evaluate_address(export, live, apt_hint=apt_hint)
    if not normalize_text(live.get("live_blob")):
        verdict["Address_Verification"] = "Not confirmed — no live address"
        if verdict.get("Address_Result") != "Incorrect":
            verdict["Address_Result"] = "Unknown"
        return finalize_address_match_fields(verdict)

    local_findings = [
        item.strip()
        for item in str(verdict.get("Address_Finding") or "").split(";")
        if item.strip()
    ]
    has_unit = bool(
        unit_identifier(
            " ".join(
                (
                    live.get("address_line2") or "",
                    live.get("street") or "",
                    live.get("live_blob") or "",
                )
            )
        )
    ) or str(verdict.get("Address_Unit_Check") or "").startswith(
        ("Match", "Present", "Mismatch")
    )
    evidence = external_address_evidence(
        live,
        has_unit=has_unit,
        component_mismatches=local_findings,
        log_fn=log_fn,
    )
    external_status, confirmed_wrong, provider, confirmed_details = (
        _external_verification_status(live, evidence)
    )
    geo = evidence.get("geoapify") or {}
    confidence = float(geo.get("confidence") or 0)
    verdict["Address_Verification"] = (
        f"{external_status} — {provider}"
        + (f" ({confidence:.2f})" if geo.get("status") == "ok" else "")
    )
    verdict["Address_Confidence"] = (
        f"{confidence:.2f}" if geo.get("status") == "ok" else ""
    )
    if geo.get("formatted"):
        verdict["Address_Standardized"] = normalize_text(geo.get("formatted"))

    if confirmed_wrong:
        external_fixes: list[str] = []
        for component in confirmed_wrong:
            pair = confirmed_details.get(component)
            if not pair:
                continue
            live_val, provider_val = pair
            finding, fix = _external_mismatch_messages(
                component, live_val, provider_val, provider
            )
            local_findings.append(finding)
            external_fixes.append(fix)
        if external_fixes:
            existing_fix = str(verdict.get("Address_Fix") or "").strip()
            verdict["Address_Fix"] = "; ".join(
                part for part in (existing_fix, *external_fixes) if part
            )
        details = str(verdict.get("Address_Detail") or "")
        detail_parts = [
            f"{component}: CRM {confirmed_details[component][0]} vs provider {confirmed_details[component][1]}"
            for component in confirmed_wrong
            if component in confirmed_details
        ]
        verdict["Address_Detail"] = "; ".join(
            part for part in (details, "; ".join(detail_parts)) if part
        )

    if not has_unit and building_may_require_unit(evidence.get("building") or {}):
        verdict["Address_Unit_Check"] = "Unit may be required"
        verdict["Address_Warning"] = (
            "Unit may be required — Geoapify identifies a multi-unit building"
        )

    local_findings = list(dict.fromkeys(local_findings))
    verdict["Address_Finding"] = "; ".join(local_findings)
    if local_findings:
        verdict["Address_Result"] = "Incorrect"
    elif external_status == "Confirmed":
        verdict["Address_Result"] = "OK"
    elif external_status == "Incorrect":
        verdict["Address_Result"] = "Incorrect"
    else:
        verdict["Address_Result"] = "Unknown"
    return finalize_address_match_fields(verdict)
