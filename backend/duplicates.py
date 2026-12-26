"""Normalized address matching for Openporch Homes duplicate checks."""
from __future__ import annotations

import re

STREET_SUFFIXES = {
    "street": "st",
    "st": "st",
    "avenue": "ave",
    "ave": "ave",
    "road": "rd",
    "rd": "rd",
    "drive": "dr",
    "dr": "dr",
    "boulevard": "blvd",
    "blvd": "blvd",
    "lane": "ln",
    "ln": "ln",
    "court": "ct",
    "ct": "ct",
    "place": "pl",
    "pl": "pl",
    "circle": "cir",
    "cir": "cir",
    "way": "way",
}
ZIP_RE = re.compile(r"\b(\d{5})(?:-\d{4})?\b")
HOUSE_LIST_STATUSES = {"public", "delisted"}
REVIEW_LIST_STATUSES = {"pending"}


def list_name_for_status(status, override=""):
    custom = str(override or "").strip()
    if custom:
        return custom
    value = str(status or "").strip().lower()
    if value in REVIEW_LIST_STATUSES:
        return "Review List"
    return "House List"


def normalize_address_text(value):
    text = str(value or "").strip().lower()
    if not text:
        return ""
    text = text.replace("&", " and ")
    text = re.sub(r"[^\w\s]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    tokens = [STREET_SUFFIXES.get(token, token) for token in text.split()]
    return " ".join(tokens)


def extract_zip(address, zip_code=""):
    explicit = re.sub(r"\D", "", str(zip_code or ""))[:5]
    if len(explicit) == 5:
        return explicit
    match = ZIP_RE.search(str(address or ""))
    return match.group(1) if match else ""


def street_fragment(address):
    raw = str(address or "").strip()
    if not raw:
        return ""
    return raw.split(",")[0].strip()


def compose_address_text(address, city="", zip_code="", state=""):
    parts = [str(address or "").strip()]
    hay = " ".join(parts).lower()
    city_text = str(city or "").strip()
    state_text = str(state or "").strip()
    zip_text = extract_zip(address, zip_code)
    if city_text and city_text.lower() not in hay:
        parts.append(city_text)
        hay = " ".join(parts).lower()
    if state_text and state_text.lower() not in hay:
        parts.append(state_text)
        hay = " ".join(parts).lower()
    if zip_text and zip_text not in hay:
        parts.append(zip_text)
    return " ".join(part for part in parts if part)


def address_fingerprint(address, city="", zip_code="", state=""):
    composed = compose_address_text(address, city, zip_code, state)
    street = normalize_address_text(street_fragment(address) or composed)
    city_key = normalize_address_text(city)
    if not city_key:
        bits = [part.strip() for part in str(address or "").split(",") if part.strip()]
        if len(bits) >= 2:
            city_key = normalize_address_text(re.sub(r"\b(ca|california|fl|florida)\b", " ", bits[1], flags=re.I))
            city_key = ZIP_RE.sub(" ", city_key)
            city_key = normalize_address_text(city_key)
    return {
        "key": normalize_address_text(composed),
        "street": street,
        "city": city_key,
        "zip": extract_zip(address, zip_code),
        "composed": composed,
    }


def fingerprints_match(left, right):
    if not left or not right:
        return False
    if left.get("key") and left.get("key") == right.get("key"):
        return True
    if not left.get("street") or left.get("street") != right.get("street"):
        return False
    left_city = left.get("city") or ""
    right_city = right.get("city") or ""
    if left_city and right_city and left_city != right_city:
        return False
    left_zip = left.get("zip") or ""
    right_zip = right.get("zip") or ""
    if left_zip and right_zip and left_zip != right_zip:
        return False
    return True


def house_fingerprint(house):
    if house is None:
        return address_fingerprint("")
    getter = house.get if isinstance(house, dict) else lambda key, default="": house[key] if key in house.keys() else default
    return address_fingerprint(
        getter("address", ""),
        getter("city", ""),
        getter("zip_code", ""),
        getter("state", ""),
    )


def match_payload(house):
    getter = house.get if isinstance(house, dict) else lambda key, default="": house[key] if key in house.keys() else default
    status = getter("status", "")
    override = getter("list_name", "")
    return {
        "id": getter("id", ""),
        "address": getter("address", ""),
        "title": getter("title", ""),
        "status": status,
        "list_name": list_name_for_status(status, override),
        "city": getter("city", ""),
    }


def find_duplicate_matches(candidate, houses, exclude_id=""):
    fingerprint = candidate if isinstance(candidate, dict) and "key" in candidate else house_fingerprint(
        candidate if isinstance(candidate, dict) else {"address": candidate}
    )
    if not fingerprint.get("key") and not fingerprint.get("street"):
        return []
    matches = []
    seen = set()
    for house in houses or []:
        house_id = house.get("id") if isinstance(house, dict) else house["id"]
        if exclude_id and house_id == exclude_id:
            continue
        if house_id in seen:
            continue
        if fingerprints_match(fingerprint, house_fingerprint(house)):
            seen.add(house_id)
            matches.append(match_payload(house))
    return matches


def duplicate_warning_text(matches):
    if not matches:
        return ""
    lists = []
    for item in matches:
        name = item.get("list_name") or list_name_for_status(item.get("status"))
        if name not in lists:
            lists.append(name)
    pretty = []
    for name in lists:
        pretty.append("this batch" if name == "this batch" else f"the {name}")
    if len(pretty) == 1:
        where = pretty[0]
    elif len(pretty) == 2:
        where = f"{pretty[0]} and {pretty[1]}"
    else:
        where = ", ".join(pretty)
    sample = matches[0]
    label = sample.get("address") or sample.get("title") or "this address"
    return f"Duplicate found: This address already exists in {where} ({label})."


def duplicate_fields(matches):
    warning = duplicate_warning_text(matches)
    return {
        "is_duplicate": bool(matches),
        "matches": matches,
        "existing_matches": matches,
        "duplicate_warning": warning,
        "duplicate_lists": list(dict.fromkeys(item.get("list_name") for item in matches if item.get("list_name"))),
    }
