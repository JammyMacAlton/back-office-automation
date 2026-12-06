"""Provider-neutral CK-A address verification.

Geoapify is the primary building/street lookup.  The free US Census geocoder
is a fail-soft second opinion when Geoapify is unavailable, uncertain, or
disagrees with an input component.  Neither service proves USPS deliverability
or that a particular apartment exists.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlencode
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)

GEOAPIFY_SEARCH_URL = "https://api.geoapify.com/v1/geocode/search"
GEOAPIFY_DETAILS_URL = "https://api.geoapify.com/v2/place-details"
CENSUS_ADDRESS_URL = "https://geocoding.geo.census.gov/geocoder/locations/address"
GEO_CONFIDENCE_ACCEPT = 0.80
HTTP_TIMEOUT_SECONDS = 15

_BOT_ROOT = Path(__file__).resolve().parent.parent
_cache_lock = threading.Lock()
_geo_cache: dict[str, dict[str, Any]] = {}
_census_cache: dict[str, dict[str, Any]] = {}
_building_cache: dict[str, dict[str, Any]] = {}


def _norm(value: Any) -> str:
    return " ".join(str(value or "").replace("\u00a0", " ").strip().split())


def _cache_key(parts: dict[str, str]) -> str:
    return "|".join(
        _norm(parts.get(key)).casefold()
        for key in ("street", "city", "state", "postal_code")
    )


def _read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return values
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip("\"'")
    return values


def geoapify_api_key() -> str:
    """Resolve the secret without ever logging or returning its source path."""
    direct = os.environ.get("GEOAPIFY_API_KEY", "").strip()
    if direct:
        return direct
    for path in (
        _BOT_ROOT / "source" / ".env",
        _BOT_ROOT / ".env",
        _BOT_ROOT.parent.parent / ".env",
    ):
        value = _read_env_file(path).get("GEOAPIFY_API_KEY", "").strip()
        if value:
            return value
    return ""


def _get_json(url: str, params: dict[str, Any]) -> dict[str, Any]:
    request = Request(
        f"{url}?{urlencode(params)}",
        headers={"Accept": "application/json", "User-Agent": "ClarkKentBot/1"},
    )
    with urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        return json.load(response)


def _address_text(parts: dict[str, str]) -> str:
    return ", ".join(
        value
        for value in (
            _norm(parts.get("street")),
            _norm(parts.get("city")),
            " ".join(
                value
                for value in (
                    _norm(parts.get("state")),
                    _norm(parts.get("postal_code")),
                )
                if value
            ),
            "United States",
        )
        if value
    )


def _geoapify_query(parts: dict[str, str], token: str) -> dict[str, Any]:
    """Prefer structured components; free-form remains for PO boxes/odd streets."""
    raw_street = _norm(parts.get("street"))
    match = re.match(r"^(\d+[A-Za-z]?(?:-\d+[A-Za-z]?)?)\s+(.+)$", raw_street)
    if match and "PO BOX" not in raw_street.upper():
        street_name = re.sub(
            r"\s+(?:(?:apt|apartment|unit|ste|suite|lot|bldg|building)\b\.?|#)\s*.*$",
            "",
            match.group(2),
            flags=re.IGNORECASE,
        ).strip()
        return {
            "housenumber": match.group(1),
            "street": street_name,
            "city": _norm(parts.get("city")),
            "state": _norm(parts.get("state")),
            "postcode": _norm(parts.get("postal_code")),
            "country": "United States",
            "format": "json",
            "limit": 1,
            "apiKey": token,
        }
    return {
        "text": _address_text(parts),
        "filter": "countrycode:us",
        "format": "json",
        "limit": 1,
        "apiKey": token,
    }


def lookup_geoapify(
    parts: dict[str, str],
    *,
    api_key: str | None = None,
) -> dict[str, Any]:
    """Return a compact, cacheable Geoapify result."""
    key = _cache_key(parts)
    with _cache_lock:
        if key in _geo_cache:
            return dict(_geo_cache[key])

    token = (api_key if api_key is not None else geoapify_api_key()).strip()
    if not token:
        result: dict[str, Any] = {
            "status": "unavailable",
            "reason": "GEOAPIFY_API_KEY is not configured",
        }
    else:
        try:
            payload = _get_json(
                GEOAPIFY_SEARCH_URL,
                _geoapify_query(parts, token),
            )
            rows = payload.get("results") or []
            if not rows:
                result = {"status": "no_match"}
            else:
                row = rows[0] or {}
                rank = row.get("rank") or {}
                result = {
                    "status": "ok",
                    "formatted": _norm(row.get("formatted")),
                    "housenumber": _norm(row.get("housenumber")),
                    "street": _norm(row.get("street")),
                    "city": _norm(row.get("city")),
                    "state": _norm(row.get("state_code") or row.get("state")),
                    "postal_code": _norm(row.get("postcode")),
                    "result_type": _norm(row.get("result_type")),
                    "category": _norm(row.get("category")),
                    "place_id": _norm(row.get("place_id")),
                    "confidence": float(rank.get("confidence") or 0),
                    "confidence_city": float(rank.get("confidence_city_level") or 0),
                    "confidence_street": float(rank.get("confidence_street_level") or 0),
                    "confidence_building": float(
                        rank.get("confidence_building_level") or 0
                    ),
                    "match_type": _norm(rank.get("match_type")),
                }
        except Exception as exc:  # network/quota errors must not fail analysis
            result = {
                "status": "error",
                "reason": f"{type(exc).__name__}: {exc}".strip().rstrip(":"),
            }
    with _cache_lock:
        _geo_cache[key] = dict(result)
    return result


def lookup_census(parts: dict[str, str]) -> dict[str, Any]:
    """Use the free Census address-range geocoder as a second opinion."""
    key = _cache_key(parts)
    with _cache_lock:
        if key in _census_cache:
            return dict(_census_cache[key])
    try:
        payload = _get_json(
            CENSUS_ADDRESS_URL,
            {
                "street": _norm(parts.get("street")),
                "city": _norm(parts.get("city")),
                "state": _norm(parts.get("state")),
                "zip": _norm(parts.get("postal_code")),
                "benchmark": "Public_AR_Current",
                "format": "json",
            },
        )
        matches = ((payload.get("result") or {}).get("addressMatches") or [])
        if not matches:
            result: dict[str, Any] = {"status": "no_match"}
        else:
            row = matches[0] or {}
            components = row.get("addressComponents") or {}
            street = " ".join(
                value
                for value in (
                    _norm(components.get("fromAddress")),
                    _norm(components.get("preDirection")),
                    _norm(components.get("streetName")),
                    _norm(components.get("suffixType")),
                    _norm(components.get("suffixDirection")),
                )
                if value
            )
            result = {
                "status": "ok",
                "formatted": _norm(row.get("matchedAddress")),
                "street": street,
                "city": _norm(components.get("city")),
                "state": _norm(components.get("state")),
                "postal_code": _norm(components.get("zip")),
            }
    except Exception as exc:
        result = {
            "status": "error",
            "reason": f"{type(exc).__name__}: {exc}".strip().rstrip(":"),
        }
    with _cache_lock:
        _census_cache[key] = dict(result)
    return result


def _building_object(payload: dict[str, Any]) -> dict[str, Any]:
    for feature in payload.get("features") or []:
        properties = (feature or {}).get("properties") or {}
        building = properties.get("building")
        if isinstance(building, dict):
            return building
    return {}


def lookup_geoapify_building(
    place_id: str,
    *,
    api_key: str | None = None,
) -> dict[str, Any]:
    """Return building-type evidence when Geoapify has it."""
    place = _norm(place_id)
    if not place:
        return {"status": "skipped", "reason": "no place id"}
    with _cache_lock:
        if place in _building_cache:
            return dict(_building_cache[place])
    token = (api_key if api_key is not None else geoapify_api_key()).strip()
    if not token:
        return {"status": "unavailable", "reason": "GEOAPIFY_API_KEY is not configured"}
    try:
        payload = _get_json(
            GEOAPIFY_DETAILS_URL,
            {"id": place, "features": "building", "apiKey": token},
        )
        building = _building_object(payload)
        result = {
            "status": "ok" if building else "no_data",
            "type": _norm(building.get("type")),
            "use": _norm(building.get("use")),
            "units": _norm(building.get("units")),
            "flats": _norm(building.get("flats")),
        }
    except Exception as exc:
        result = {
            "status": "error",
            "reason": f"{type(exc).__name__}: {exc}".strip().rstrip(":"),
        }
    with _cache_lock:
        _building_cache[place] = dict(result)
    return result


def building_may_require_unit(building: dict[str, Any]) -> bool:
    if building.get("status") != "ok":
        return False
    labels = " ".join(
        _norm(building.get(key)).casefold() for key in ("type", "use")
    )
    if any(
        token in labels
        for token in ("apart", "multi", "dorm", "residential units", "flats")
    ):
        return True
    for key in ("units", "flats"):
        raw = _norm(building.get(key))
        try:
            if int(float(raw)) > 1:
                return True
        except (TypeError, ValueError):
            continue
    return False


def external_address_evidence(
    parts: dict[str, str],
    *,
    has_unit: bool,
    component_mismatches: list[str] | None = None,
    log_fn: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Gather external evidence while keeping all providers fail-soft."""
    _log = log_fn or (lambda msg: logger.info("%s", msg))
    geo = lookup_geoapify(parts)
    geo_conf = float(geo.get("confidence") or 0)
    rough_dispute = False
    if geo.get("status") == "ok":
        comparisons = (
            ("city", "city"),
            ("state", "state"),
            ("postal_code", "postal_code"),
        )
        rough_dispute = any(
            _norm(parts.get(live_key)).casefold()
            and _norm(geo.get(provider_key)).casefold()
            and _norm(parts.get(live_key)).casefold()
            != _norm(geo.get(provider_key)).casefold()
            for live_key, provider_key in comparisons
        )
        live_street = _norm(parts.get("street")).casefold()
        geo_street = " ".join(
            value
            for value in (
                _norm(geo.get("housenumber")).casefold(),
                _norm(geo.get("street")).casefold(),
            )
            if value
        )
        if live_street and geo_street and live_street != geo_street:
            rough_dispute = True
    needs_census = (
        geo.get("status") != "ok"
        or geo_conf < GEO_CONFIDENCE_ACCEPT
        or bool(component_mismatches)
        or rough_dispute
    )
    census = lookup_census(parts) if needs_census else {"status": "not_needed"}
    building: dict[str, Any] = {"status": "not_needed"}
    if (
        not has_unit
        and geo.get("status") == "ok"
        and (
            geo.get("result_type") in ("building", "amenity")
            or float(geo.get("confidence_building") or 0) >= GEO_CONFIDENCE_ACCEPT
        )
        and geo.get("place_id")
    ):
        building = lookup_geoapify_building(str(geo["place_id"]))
    _log(
        "CK-A-08 address verify "
        f"Geoapify={geo.get('status')} confidence={geo_conf:.2f} "
        f"Census={census.get('status')} building={building.get('status')}"
    )
    return {"geoapify": geo, "census": census, "building": building}
