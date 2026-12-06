"""PrivateCompany2 dealer starting URLs (QoL-N27).

Processing is unchanged — only the dealer slug / starting link switches.

Store 1: https://www.privatecompany2.example.com/dealers/<dealer-store-1>
Store 2: https://www.privatecompany2.example.com/dealers/<dealer-store-2>
Store 3: https://www.privatecompany2.example.com/dealers/<dealer-store-3>
"""

from __future__ import annotations

PRIVATECOMPANY2_STORE_SLUGS = {
    "1": "<dealer-store-1>",
    "2": "<dealer-store-2>",
    "3": "<dealer-store-3>",
}
PRIVATECOMPANY2_STORE_IDS = {
    "1": "4159",
    "2": "4670",
    "3": "5728",
}
PRIVATECOMPANY2_STORE_LABELS = {
    "1": "Store 1 (PRIV-1)",
    "2": "Store 2 (PRIV-2)",
    "3": "Store 3 (PRIV-3)",
}
DEFAULT_PRIVATECOMPANY2_STORE = "2"
PRIVATECOMPANY2_BASE = "https://www.privatecompany2.example.com/dealers"

_ALIASES = {
    "1": "1",
    "store1": "1",
    "store 1": "1",
    "priv-1": "1",
    "priv-1": "1",
    "<dealer-store-1>": "1",
    "2": "2",
    "store2": "2",
    "store 2": "2",
    "priv-2": "2",
    "priv-2": "2",
    "<dealer-store-2>": "2",
    "privatecompany 2": "2",
    "privatecompany-2": "2",
    "3": "3",
    "store3": "3",
    "store 3": "3",
    "priv-3": "3",
    "priv-3": "3",
    "<dealer-store-3>": "3",
    "privatecompany 3": "3",
    "privatecompany-3": "3",
    "privatecompany 1": "1",
    "privatecompany-1": "1",
}


def allowed_dealer_labels(allowed: tuple[str, ...]) -> str:
    """Human-readable dealer labels for CSV validation errors."""
    seen: set[str] = set()
    parts: list[str] = []
    for key in allowed:
        for label in (
            PRIVATECOMPANY2_STORE_LABELS.get(key, f"Store {key}"),
            f"PrivateCompany {key}",
        ):
            if label not in seen:
                seen.add(label)
                parts.append(label)
    return ", ".join(parts)


def parse_csv_row_dealer(
    raw: object,
    *,
    allowed: tuple[str, ...] = ("2", "3"),
    row_index: int | None = None,
) -> dict[str, str]:
    """Validate a CSV Dealer cell; return store metadata for the payment row."""
    prefix = f"Row {row_index}: " if row_index is not None else ""
    text = str(raw or "").strip()
    if not text:
        raise ValueError(f"{prefix}Dealer is required")
    try:
        store = normalize_privatecompany2_store(text)
    except ValueError as exc:
        raise ValueError(f"{prefix}{exc}") from exc
    if store not in allowed:
        hint = allowed_dealer_labels(allowed)
        raise ValueError(
            f"{prefix}Dealer must be one of: {hint}. Got {text!r}."
        )
    return {
        "privatecompany2_store": store,
        "dealer_slug": resolve_dealer_slug(store),
        "dealer": store_label(store),
    }


def normalize_privatecompany2_store(value: object, default: str = DEFAULT_PRIVATECOMPANY2_STORE) -> str:
    raw = str(value or "").strip()
    if not raw:
        return default
    key = _ALIASES.get(raw.lower())
    if key:
        return key
    raise ValueError(
        f"Unknown PrivateCompany2 store {raw!r} — use 1 ({PRIVATECOMPANY2_STORE_SLUGS['1']}), "
        f"2 ({PRIVATECOMPANY2_STORE_SLUGS['2']}), or 3 ({PRIVATECOMPANY2_STORE_SLUGS['3']})."
    )


def resolve_dealer_slug(store: object = "", default: str = DEFAULT_PRIVATECOMPANY2_STORE) -> str:
    return PRIVATECOMPANY2_STORE_SLUGS[normalize_privatecompany2_store(store, default)]


def resolve_dealer_id(store: object = "", default: str = DEFAULT_PRIVATECOMPANY2_STORE) -> str:
    return PRIVATECOMPANY2_STORE_IDS[normalize_privatecompany2_store(store, default)]


def store_label(store: object = "", default: str = DEFAULT_PRIVATECOMPANY2_STORE) -> str:
    key = normalize_privatecompany2_store(store, default)
    return f"Store {key}"


def dealer_base_url(store: object = "", default: str = DEFAULT_PRIVATECOMPANY2_STORE) -> str:
    return f"{PRIVATECOMPANY2_BASE}/{resolve_dealer_slug(store, default)}"


def loan_page_url(
    loan_id: object,
    store: object = "",
    *,
    fragment: str = "",
    default: str = DEFAULT_PRIVATECOMPANY2_STORE,
) -> str:
    url = f"{dealer_base_url(store, default)}/loans/{loan_id}"
    frag = (fragment or "").strip()
    if frag:
        if not frag.startswith("#"):
            frag = "#" + frag
        url += frag
    return url


def loans_list_url(store: object = "", default: str = DEFAULT_PRIVATECOMPANY2_STORE) -> str:
    return dealer_base_url(store, default) + "/loans"


def loan_url_template(
    store: object = "",
    *,
    fragment: str = "",
    default: str = DEFAULT_PRIVATECOMPANY2_STORE,
) -> str:
    return loan_page_url("{loan_id}", store, fragment=fragment, default=default)


def apply_dealer_slug(store: object, *, module=None, attr: str = "DEALER_SLUG") -> str:
    slug = resolve_dealer_slug(store)
    if module is not None:
        setattr(module, attr, slug)
    return slug


def extra_worker_kwargs_for_store(
    job: dict,
    *,
    allowed: tuple[str, ...] = ("1", "2", "3"),
) -> dict:
    """Store chosen in the drawer. A blank choice is an error, never Store 2."""
    raw = str(job.get("privatecompany2_store") or "").strip()
    if not raw:
        raise ValueError("Choose a PrivateCompany2 store before starting.")
    store = normalize_privatecompany2_store(raw)
    if store not in allowed:
        labels = ", ".join(f"Store {k}" for k in allowed)
        raise ValueError(f"PrivateCompany2 Store must be one of: {labels}.")
    return {"privatecompany2_store": store, "dealer_slug": resolve_dealer_slug(store)}


def validate_job_store(
    job: dict,
    *,
    allowed: tuple[str, ...] = ("1", "2", "3"),
    required: bool = False,
) -> list[str]:
    raw = str(job.get("privatecompany2_store") or "").strip()
    if not raw:
        if required:
            return ["Choose a PrivateCompany2 store before starting."]
        return []
    try:
        store = normalize_privatecompany2_store(raw)
    except ValueError as exc:
        return [str(exc)]
    if store not in allowed:
        labels = ", ".join(f"Store {k}" for k in allowed)
        return [f"PrivateCompany2 Store must be one of: {labels}."]
    return []
