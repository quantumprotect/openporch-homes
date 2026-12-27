"""Parse Florida and California rental .txt reports and build the house-info prompt."""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from urllib.parse import urlparse

LOG = logging.getLogger("openporch.rental_report")

PROMPT_PATH = Path(__file__).resolve().parent / "california_rental_report_prompt.txt"
FLORIDA_PROMPT_PATH = Path(__file__).resolve().parent / "florida_amh_rental_report_prompt.txt"
BEGIN_MARK = "===BEGIN_CALIFORNIA_RENTAL_REPORT==="
END_MARK = "===END_CALIFORNIA_RENTAL_REPORT==="
ADDRESSES_RE = re.compile(
    r"(?m)^\[ADDRESSES_START\]\n.*?\n\[ADDRESSES_END\]\s*\Z",
    re.DOTALL,
)
PROPERTY_RE = re.compile(
    r"---PROPERTY_START\s*\[(\d+)\]---\s*(.*?)\s*---PROPERTY_END\s*\[\1\]---",
    re.DOTALL | re.IGNORECASE,
)
FENCE_RE = re.compile(
    r"```(?:text|txt|plaintext|markdown|md)?\s*\n?(.*?)```",
    re.DOTALL | re.IGNORECASE,
)
KEY_LINE_RE = re.compile(r"^([A-Z][A-Z0-9_]{1,80})\s*:\s*(.*)$")
ALIAS_LINE_RE = re.compile(r"^(.{2,80}?)\s*:\s*(.*)$")
SECTION_RE = re.compile(r"^\[SECTION_[0-9]{2}_[A-Z0-9_]+\]$")
EMPTY_TOKENS = {"", "n/a", "na", "none", "null", "nil", "-", "—"}
STATE_NAME_TO_CODE = {
    "ca": "CA",
    "california": "CA",
    "fl": "FL",
    "florida": "FL",
}
STATE_TOKEN = r"CA|California|FL|Florida"
NORMALIZED_ADDRESS_RE = re.compile(
    rf"^(?P<street>.+?),\s*(?P<city>[^,]+),\s*(?P<state>{STATE_TOKEN})\s+(?P<zip>\d{{5}}(?:-\d{{4}})?)\s*$",
    re.IGNORECASE,
)
CITY_ZIP_RE = re.compile(
    rf"(?P<city>[A-Za-z .'-]+),\s*(?P<state>{STATE_TOKEN})\s+(?P<zip>\d{{5}}(?:-\d{{4}})?)",
    re.IGNORECASE,
)
STATE_IN_TEXT_RE = re.compile(
    rf"(?:,\s*|\s+)(?P<state>{STATE_TOKEN})(?:\s+\d{{5}}(?:-\d{{4}})?)?\b",
    re.IGNORECASE,
)
ZIP_RE = re.compile(r"\b(\d{5})(?:-\d{4})?\b")

REPORT_KEYS = (
    "INPUT_ADDRESS",
    "NORMALIZED_ADDRESS",
    "COUNTY",
    "LISTING_STATUS",
    "PRIMARY_LISTING_URL",
    "SECONDARY_LISTING_URLS",
    "DATA_VERIFICATION_DATE",
    "SOURCES_USED",
    "MONTHLY_RENT_USD",
    "OTHER_SITE_RENT_PRICES",
    "ESTIMATED_RENT_USD",
    "SECURITY_DEPOSIT_USD",
    "APPLICATION_FEE_USD",
    "LEASE_DURATION_OPTIONS",
    "AVAILABLE_DATE",
    "MOVE_IN_SPECIALS",
    "UTILITIES_INCLUDED",
    "UTILITIES_TENANT_PAYS",
    "HOA_FEE_TENANT_RESPONSIBILITY",
    "RENTERS_INSURANCE_REQUIRED",
    "MIN_CREDIT_SCORE_REQUIRED",
    "INCOME_REQUIREMENT",
    "SMOKING_POLICY",
    "AB_1482_RENT_CAP_STATUS",
    "LOCAL_RENT_CONTROL_ORDINANCE",
    "SECURITY_DEPOSIT_CA_LEGAL_CAP_NOTE",
    "PROPERTY_TYPE",
    "BEDROOMS",
    "BATHROOMS_TOTAL",
    "BATHROOMS_BREAKDOWN",
    "LIVING_AREA_SQFT",
    "LOT_SIZE",
    "YEAR_BUILT",
    "STORIES",
    "FURNISHED_STATUS",
    "FLOORING",
    "HEATING",
    "COOLING_AC",
    "LAUNDRY",
    "APPLIANCES_INCLUDED",
    "FIREPLACE",
    "OUTDOOR_SPACE",
    "POOL_OR_SPA",
    "ACCESSIBILITY_FEATURES",
    "SOLAR_PANELS",
    "PARKING_TYPE",
    "PARKING_SPACES_COUNT",
    "PARKING_FEE_MONTHLY_USD",
    "EV_CHARGING",
    "PETS_ALLOWED",
    "PET_DEPOSIT_USD",
    "PET_RENT_MONTHLY_USD",
    "PET_RESTRICTIONS",
    "PRIMARY_IMAGE_URL",
    "ALL_IMAGE_URLS",
    "FLOOR_PLAN_URLS",
    "VIRTUAL_TOUR_3D_URLS",
    "VIDEO_TOUR_URLS",
    "STREET_VIEW_URL",
    "NEIGHBORHOOD_NAME",
    "WALK_SCORE",
    "TRANSIT_SCORE",
    "BIKE_SCORE",
    "ASSIGNED_ELEMENTARY_SCHOOL",
    "ASSIGNED_MIDDLE_SCHOOL",
    "ASSIGNED_HIGH_SCHOOL",
    "NEAREST_TRANSIT_AND_FREEWAYS",
    "INTERNET_PROVIDERS_AND_MAX_SPEED",
    "NEARBY_ESSENTIALS",
    "FEMA_FLOOD_ZONE",
    "CAL_FIRE_WILDFIRE_ZONE",
    "EARTHQUAKE_AND_LIQUEFACTION_RISK",
    "CLIMATE_RISK_SCORES",
    "PROPERTY_MANAGER_OR_BROKERAGE",
    "LISTING_CONTACT_PHONE",
    "LISTING_CONTACT_EMAIL_OR_URL",
    "ASSESSOR_OWNER_OF_RECORD",
    "ASSESSOR_PARCEL_NUMBER_APN",
    "RENTAL_AND_PRICE_HISTORY",
    "LISTING_DESCRIPTION_CLEAN",
    "RED_FLAGS_OR_VERIFY_ITEMS",
)

AMENITY_KEYS = (
    "UTILITIES_INCLUDED",
    "FURNISHED_STATUS",
    "FLOORING",
    "HEATING",
    "COOLING_AC",
    "LAUNDRY",
    "APPLIANCES_INCLUDED",
    "FIREPLACE",
    "OUTDOOR_SPACE",
    "POOL_OR_SPA",
    "ACCESSIBILITY_FEATURES",
    "SOLAR_PANELS",
    "EV_CHARGING",
)
SKIP_AMENITY_VALUES = {"no", "none", "unfurnished", "n/a"}
OPTIONAL_REPORT_KEYS = {"OTHER_SITE_RENT_PRICES", "COMPETITOR_RENT_PRICES"}
RENT_COMPARISON_KEYS = ("OTHER_SITE_RENT_PRICES", "COMPETITOR_RENT_PRICES")
MAX_RENT_COMPARISONS = 20
MAX_HOUSE_IMAGES = 40
AMH_IMAGE_HOSTS = ("amh.com", "cdn.amh.com")
ZILLOW_IMAGE_HOSTS = ("zillowstatic.com", "zillow.com", "zillow.net")
REDFIN_IMAGE_HOSTS = ("cdn-redfin.com", "redfin.com")
RENT_IMAGE_HOSTS = (
    "rent.com",
    "rentcafe.com",
    "forrent.com",
    "rentpath.com",
)
TOUR_FIELD_ALIASES = {
    "VIRTUAL_TOUR_3D_URLS",
    "VIRTUAL_TOUR_3D_URL",
    "VIRTUAL_TOUR_URL",
    "VIRTUAL_TOUR_URLS",
    "VIRTUAL_TOUR_LINK",
    "VIRTUAL_TOUR",
    "3D_TOUR_LINK",
    "3D_TOUR_URL",
    "3D_TOUR_URLS",
    "3D_TOUR",
    "3DTOUR_LINK",
    "3DTOUR_URL",
    "3DTOUR",
    "MATTERPORT",
    "MATTERPORT_URL",
    "MATTERPORT_LINK",
    "INSIDEMAPS",
    "INSIDEMAPS_URL",
    "WALKTHROUGH_TOUR",
    "WALKTHROUGH_URL",
}
JSON_TOUR_KEYS = (
    "virtual_tour_url",
    "virtualTourUrl",
    "virtual_tour",
    "virtualTour",
    "3D Tour Link",
    "3D Tour URL",
    "3D Tour",
    "3d_tour_link",
    "3d_tour_url",
    "3d_tour",
    "Virtual Tour",
    "Virtual Tour Link",
    "Virtual Tour URL",
    "Matterport",
    "matterport",
    "VIRTUAL_TOUR_3D_URLS",
)
AMH_BRAND_RE = re.compile(
    r"(?i)(?:https?://)?(?:www\.)?(?:cdn\.)?amh\.com\S*"
    r"|\bamerican homes 4 rent(?:,?\s*l\.?p\.?)?\b"
    r"|\bamh homes\b"
    r"|\bamh living\b"
    r"|\bah4r\b"
    r"|\bamh\b"
)
AMH_SOURCE_RE = re.compile(
    r"(?i)(?:^|[^a-z0-9])(?:amh(?:\s+homes)?|american homes 4 rent|ah4r)(?:$|[^a-z0-9])"
    r"|amh\.com"
)
RENTER_FACING_REPORT_KEYS = (
    "LISTING_DESCRIPTION_CLEAN",
    "RED_FLAGS_OR_VERIFY_ITEMS",
    "MOVE_IN_SPECIALS",
    "PROPERTY_MANAGER_OR_BROKERAGE",
    "LISTING_CONTACT_EMAIL_OR_URL",
    "PET_RESTRICTIONS",
    "NEIGHBORHOOD_NAME",
)


class ReportParseError(ValueError):
    def __init__(self, message, diagnostics=None):
        super().__init__(message)
        self.diagnostics = diagnostics or {}


def normalize_prompt_state(value):
    code = normalize_state_code(value)
    if code in {"CA", "FL"}:
        return code
    lowered = str(value or "").strip().lower()
    if lowered in {"auto", "detect", ""}:
        return ""
    return ""


def prompt_state_for_addresses(addresses, explicit=""):
    requested = normalize_prompt_state(explicit)
    if requested:
        return requested
    found = []
    for address in addresses or []:
        state = infer_state_from_text(address) or state_from_zip(extract_zip_code(address))
        if state in {"CA", "FL"} and state not in found:
            found.append(state)
    if len(found) == 1:
        return found[0]
    return "CA"


def load_prompt_template(state="CA"):
    path = FLORIDA_PROMPT_PATH if normalize_prompt_state(state) == "FL" else PROMPT_PATH
    return path.read_text(encoding="utf-8").strip() + "\n"


def load_prompt_templates():
    return {
        "CA": load_prompt_template("CA").strip(),
        "FL": load_prompt_template("FL").strip(),
    }


def normalize_state_code(value):
    text = str(value or "").strip()
    if not text:
        return ""
    mapped = STATE_NAME_TO_CODE.get(text.lower())
    if mapped:
        return mapped
    if len(text) == 2 and text.isalpha():
        return text.upper()
    return ""


def infer_state_from_text(value):
    text = str(value or "").strip()
    if not text:
        return ""
    mapped = normalize_state_code(text)
    if mapped in {"CA", "FL"}:
        return mapped
    matches = list(STATE_IN_TEXT_RE.finditer(text))
    if matches:
        return normalize_state_code(matches[-1].group("state"))
    lowered = text.lower()
    if re.search(r"\bflorida\b", lowered):
        return "FL"
    if re.search(r"\bcalifornia\b", lowered):
        return "CA"
    return ""


def extract_zip_code(value):
    match = ZIP_RE.search(str(value or ""))
    return match.group(1) if match else ""


def state_from_zip(zip_code):
    digits = re.sub(r"\D", "", str(zip_code or ""))[:5]
    if len(digits) != 5:
        return ""
    number = int(digits)
    if 90000 <= number <= 96199:
        return "CA"
    if 32000 <= number <= 34999:
        return "FL"
    return ""


def resolve_house_state(explicit="", *address_parts, zip_code=""):
    for part in address_parts:
        found = infer_state_from_text(part)
        if found in {"CA", "FL"}:
            return found
    explicit_code = normalize_state_code(explicit)
    if explicit_code in {"CA", "FL"}:
        return explicit_code
    inferred_zip = zip_code or next((extract_zip_code(part) for part in address_parts if extract_zip_code(part)), "")
    zip_state = state_from_zip(inferred_zip)
    if zip_state:
        return zip_state
    return "CA"


def house_info_prompt(addresses, state=""):
    cleaned = [str(item).strip() for item in addresses if str(item).strip()]
    prompt_state = prompt_state_for_addresses(cleaned, state)
    if not cleaned:
        cleaned = [
            "<Paste Florida Address 1 here>"
            if prompt_state == "FL"
            else "<Paste California Address 1 here>"
        ]
    lines = [f"{index}. {address}" for index, address in enumerate(cleaned, start=1)]
    block = "[ADDRESSES_START]\n" + "\n".join(lines) + "\n[ADDRESSES_END]"
    template = load_prompt_template(prompt_state)
    start = template.rfind("[ADDRESSES_START]")
    end = template.rfind("[ADDRESSES_END]")
    if start >= 0 and end > start and template[start:end].count("\n") >= 1:
        return (template[:start] + block + template[end + len("[ADDRESSES_END]") :]).strip()
    return (template.rstrip() + "\n\n" + block).strip()


def normalize_report_key(value):
    text = str(value or "").strip().upper()
    text = text.replace("&", " AND ")
    text = re.sub(r"[^A-Z0-9]+", "_", text)
    return text.strip("_")


def is_tour_field_key(value):
    return normalize_report_key(value) in TOUR_FIELD_ALIASES


def is_amh_brand_text(value):
    text = str(value or "").strip()
    if not text:
        return False
    return bool(AMH_SOURCE_RE.search(text) or AMH_BRAND_RE.search(text))


def sanitize_renter_facing_text(value):
    text = "" if value is None else str(value)
    if not text:
        return ""
    cleaned = AMH_BRAND_RE.sub(" ", text)
    cleaned = re.sub(
        r"(?i)\b(?:listed|managed|operated|offered|provided|leased)\s+by\s*(?=[.!,;:]|$)",
        "",
        cleaned,
    )
    cleaned = re.sub(r"(?i)\bfrom\s*(?=[.!,]|$)", "", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    cleaned = re.sub(r"\s+([,.;:!?])", r"\1", cleaned)
    cleaned = re.sub(r"\.{2,}", ".", cleaned)
    cleaned = cleaned.strip(" \t-|,;:/")
    return cleaned.strip()


def sanitize_renter_facing_list(values):
    items = []
    seen = set()
    for item in values or []:
        cleaned = sanitize_renter_facing_text(item)
        token = cleaned.lower()
        if not cleaned or token in seen:
            continue
        seen.add(token)
        items.append(cleaned)
    return items


def is_amh_comparison(entry):
    if not isinstance(entry, dict):
        return is_amh_brand_text(entry)
    source = entry.get("source") or entry.get("website") or entry.get("name") or entry.get("site") or ""
    url = entry.get("url") or entry.get("listing_url") or entry.get("source_url") or ""
    official = entry.get("official_rent_source") or ""
    return is_amh_brand_text(source) or is_amh_brand_text(url) or is_amh_brand_text(official)


def exclude_amh_rent_comparisons(items):
    kept = []
    for item in items or []:
        if is_amh_comparison(item):
            continue
        kept.append(item)
    return kept


def extract_tour_urls_from_mapping(data):
    if not isinstance(data, dict):
        return extract_urls(data)
    urls = []
    for key in JSON_TOUR_KEYS:
        if key in data:
            urls.extend(url for url in extract_urls(data.get(key)) if url not in urls)
    for key, value in data.items():
        if is_tour_field_key(key):
            urls.extend(url for url in extract_urls(value) if url not in urls)
    return urls


def is_empty_value(value):
    return str(value or "").strip().lower() in EMPTY_TOKENS


def clean_value(value):
    text = "" if value is None else str(value).strip()
    if is_empty_value(text):
        return ""
    return text


def split_pipe_list(value):
    text = clean_value(value)
    if not text:
        return []
    parts = [part.strip() for part in re.split(r"\s*\|\s*", text) if part.strip()]
    return [part for part in parts if not is_empty_value(part)]


def extract_urls(value):
    urls = []
    for item in split_pipe_list(value) if isinstance(value, str) or value is None else value:
        text = str(item).strip()
        if text.startswith("http://") or text.startswith("https://"):
            urls.append(text)
        else:
            found = re.findall(r"https?://[^\s|]+", text)
            urls.extend(found)
    seen = set()
    ordered = []
    for url in urls:
        url = url.rstrip(").,;]")
        if url not in seen:
            seen.add(url)
            ordered.append(url)
    return ordered


def _host_matches(host, suffixes):
    host = (host or "").lower().rstrip(".")
    return any(host == suffix or host.endswith("." + suffix) for suffix in suffixes)


def image_source_family(url):
    host = (urlparse(str(url or "")).hostname or "").lower().rstrip(".")
    if not host:
        return ""
    if _host_matches(host, AMH_IMAGE_HOSTS):
        return "amh"
    if _host_matches(host, ZILLOW_IMAGE_HOSTS):
        return "zillow"
    if _host_matches(host, REDFIN_IMAGE_HOSTS):
        return "redfin"
    if _host_matches(host, RENT_IMAGE_HOSTS):
        return "rent"
    parts = [part for part in host.split(".") if part]
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return host


def select_single_source_image_urls(urls, limit=MAX_HOUSE_IMAGES):
    cleaned = []
    seen = set()
    for item in urls or []:
        url = str(item or "").strip()
        if not (url.startswith("http://") or url.startswith("https://")):
            continue
        if url in seen:
            continue
        seen.add(url)
        cleaned.append(url)
    if not cleaned:
        return []
    groups = {}
    order = []
    for url in cleaned:
        family = image_source_family(url) or url
        if family not in groups:
            groups[family] = []
            order.append(family)
        groups[family].append(url)
    if "amh" in groups:
        chosen = groups["amh"]
    elif "zillow" in groups:
        chosen = groups["zillow"]
    elif "redfin" in groups:
        chosen = groups["redfin"]
    elif "rent" in groups:
        chosen = groups["rent"]
    else:
        chosen_family = max(order, key=lambda family: (len(groups[family]), -order.index(family)))
        chosen = groups[chosen_family]
    cap = MAX_HOUSE_IMAGES if limit is None else max(0, int(limit))
    return chosen[:cap]


def parse_money(value):
    text = clean_value(value)
    if not text:
        return None
    match = re.search(r"-?\d[\d,]*(?:\.\d+)?", text.replace("$", ""))
    if not match:
        return None
    number = float(match.group(0).replace(",", ""))
    if number.is_integer():
        return int(number)
    return number


def _comparison_price(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        if number.is_integer():
            return int(number)
        return number
    return parse_money(value)


def _comparison_url(value):
    urls = extract_urls(value)
    return urls[0] if urls else ""


def parse_rent_comparison_entry(value):
    if isinstance(value, dict):
        source = clean_value(value.get("source") or value.get("website") or value.get("name") or value.get("site"))
        price = _comparison_price(value.get("price") if value.get("price") is not None else value.get("rent") or value.get("monthly_rent"))
        url = _comparison_url(value.get("url") or value.get("listing_url") or value.get("source_url") or "")
        if not source or price is None:
            return None
        entry = {"source": source[:80], "price": price}
        if url:
            entry["url"] = url
        if is_amh_comparison(entry) or is_amh_brand_text(value.get("official_rent_source")):
            return None
        return entry
    raw = clean_value(value)
    if not raw:
        return None
    url = _comparison_url(raw)
    working = raw
    if url:
        working = working.replace(url, " ")
        working = re.sub(r"\s+", " ", working).strip(" -|,;")
        working = re.sub(r"(?:\s*::\s*)+$", "", working).strip()
    source = ""
    price_text = working
    if "::" in working:
        parts = [part.strip() for part in working.split("::") if part.strip()]
        source = parts[0] if parts else ""
        price_text = parts[1] if len(parts) > 1 else ""
        if len(parts) > 2 and not url:
            url = _comparison_url(parts[2])
        if ":" in source and not price_text:
            source, price_text = source.split(":", 1)
    elif ":" in working:
        source, price_text = working.split(":", 1)
    source = clean_value(source)
    price = _comparison_price(price_text)
    if not source or price is None:
        return None
    entry = {"source": source[:80], "price": price}
    if url:
        entry["url"] = url
    if is_amh_comparison(entry):
        return None
    return entry


def parse_rent_comparisons(value):
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            try:
                return parse_rent_comparisons(json.loads(text))
            except (TypeError, ValueError, json.JSONDecodeError):
                pass
        if is_empty_value(text):
            return []
        parts = split_pipe_list(text) or [text]
        items = []
        for part in parts:
            parsed = parse_rent_comparison_entry(part)
            if parsed:
                items.append(parsed)
        return _dedupe_rent_comparisons(items)
    if isinstance(value, dict):
        parsed = parse_rent_comparison_entry(value)
        return [parsed] if parsed else []
    if isinstance(value, (list, tuple)):
        items = []
        for item in value:
            if isinstance(item, (dict, str)):
                parsed = parse_rent_comparison_entry(item)
                if parsed:
                    items.append(parsed)
        return _dedupe_rent_comparisons(items)
    return []


def _dedupe_rent_comparisons(items):
    seen = set()
    ordered = []
    for item in exclude_amh_rent_comparisons(items):
        token = (item.get("source") or "").strip().lower()
        if not token or token in seen:
            continue
        seen.add(token)
        ordered.append(item)
        if len(ordered) >= MAX_RENT_COMPARISONS:
            break
    return ordered


def rent_comparisons_from_fields(fields):
    if not isinstance(fields, dict):
        return parse_rent_comparisons(fields)
    for key in RENT_COMPARISON_KEYS:
        if key in fields and not is_empty_value(fields.get(key)):
            parsed = parse_rent_comparisons(fields.get(key))
            if parsed:
                return parsed
    if "rent_comparisons" in fields:
        return parse_rent_comparisons(fields.get("rent_comparisons"))
    if "rent_comparisons_json" in fields:
        return parse_rent_comparisons(fields.get("rent_comparisons_json"))
    return []


def parse_number(value):
    return parse_money(value)


def strip_code_fences(text):
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        return ""
    fenced = FENCE_RE.search(raw)
    if fenced and (BEGIN_MARK in fenced.group(1) or "PROPERTY_START" in fenced.group(1).upper()):
        return fenced.group(1).strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:text|txt|plaintext|markdown|md)?\s*", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"\s*```$", "", raw)
    return raw.strip()


def looks_like_rental_report(text):
    raw = strip_code_fences(text).upper()
    return BEGIN_MARK in raw or "---PROPERTY_START" in raw or "[SECTION_01_METADATA]" in raw


def parse_address_parts(normalized, fallback=""):
    source = clean_value(normalized) or clean_value(fallback)
    city = ""
    zip_code = ""
    street = source
    state = ""
    if source:
        match = NORMALIZED_ADDRESS_RE.match(source)
        if match:
            street = match.group("street").strip()
            city = match.group("city").strip()
            zip_code = match.group("zip").strip()
            state = normalize_state_code(match.group("state"))
        else:
            city_zip = CITY_ZIP_RE.search(source)
            if city_zip:
                city = city_zip.group("city").strip(" ,")
                zip_code = city_zip.group("zip").strip()
                street = source[: city_zip.start()].strip(" ,") or source
                state = normalize_state_code(city_zip.group("state"))
        if not state:
            state = infer_state_from_text(source)
        if not zip_code:
            zip_code = extract_zip_code(source)
    if fallback and fallback != source:
        if not city or not zip_code or not state:
            _street, fallback_city, fallback_zip, fallback_state = parse_address_parts(fallback, "")
            city = city or fallback_city
            zip_code = zip_code or fallback_zip
            state = state or fallback_state
            if not street or street == source:
                street = _street or street
    return street, city, zip_code, state


def amenity_items(fields):
    items = []
    seen = set()
    for key in AMENITY_KEYS:
        raw = fields.get(key) or ""
        values = split_pipe_list(raw) or ([clean_value(raw)] if clean_value(raw) else [])
        for value in values:
            lowered = value.lower()
            if lowered in SKIP_AMENITY_VALUES or lowered.startswith("no ") or lowered == "none":
                continue
            label = value if key == "APPLIANCES_INCLUDED" else f"{key.replace('_', ' ').title()}: {value}"
            if key == "APPLIANCES_INCLUDED":
                label = value
            token = label.lower()
            if token not in seen:
                seen.add(token)
                items.append(label)
    return items


def _pet_policy(fields):
    allowed = clean_value(fields.get("PETS_ALLOWED"))
    if not allowed:
        return ""
    lowered = allowed.lower()
    if lowered in {"no", "none"}:
        policy = "No pets"
    elif lowered in {"yes", "allowed"}:
        policy = "Pets allowed"
    else:
        policy = allowed
    extras = []
    deposit = clean_value(fields.get("PET_DEPOSIT_USD"))
    rent = clean_value(fields.get("PET_RENT_MONTHLY_USD"))
    restrictions = clean_value(fields.get("PET_RESTRICTIONS"))
    if deposit:
        extras.append(f"pet deposit {deposit}")
    if rent:
        extras.append(f"pet rent {rent}")
    if restrictions:
        extras.append(restrictions)
    if extras:
        return policy + " · " + " · ".join(extras)
    return policy


def _parking(fields):
    parts = []
    parking_type = clean_value(fields.get("PARKING_TYPE"))
    spaces = clean_value(fields.get("PARKING_SPACES_COUNT"))
    fee = clean_value(fields.get("PARKING_FEE_MONTHLY_USD"))
    if parking_type:
        parts.append(parking_type)
    if spaces:
        parts.append(f"{spaces} space" + ("" if spaces == "1" else "s"))
    if fee:
        parts.append(f"fee {fee}")
    return ", ".join(parts)


def _title(fields, address, city):
    beds = clean_value(fields.get("BEDROOMS"))
    property_type = clean_value(fields.get("PROPERTY_TYPE"))
    bits = []
    if beds:
        bits.append(f"{beds} bed")
    if property_type:
        bits.append(property_type)
    if city:
        bits.append(f"in {city}")
    if bits:
        return " ".join(bits)
    return address


def format_ai_notes(fields, warnings):
    lines = ["Florida and California rental report extras:"]
    for key in REPORT_KEYS:
        value = clean_value(fields.get(key))
        if value:
            lines.append(f"{key}: {value}")
    if warnings:
        lines.append("PARSE_WARNINGS: " + " | ".join(warnings))
    return "\n".join(lines)


def map_report_fields(fields, fallback_address="", property_index=1):
    warnings = []
    missing = [key for key in REPORT_KEYS if key not in fields and key not in OPTIONAL_REPORT_KEYS]
    if missing:
        warnings.append(
            f"Property {property_index} is missing {len(missing)} key(s): {', '.join(missing[:8])}"
            + ("…" if len(missing) > 8 else "")
        )
        LOG.warning(
            "report property %s missing keys: %s",
            property_index,
            ", ".join(missing),
        )
    normalized = clean_value(fields.get("NORMALIZED_ADDRESS"))
    input_address = clean_value(fields.get("INPUT_ADDRESS")) or fallback_address
    street, city, zip_code, parsed_state = parse_address_parts(normalized, input_address)
    address = normalized or input_address or street
    state = resolve_house_state(
        fields.get("STATE") or parsed_state,
        input_address,
        fallback_address,
        normalized,
        address,
        zip_code=zip_code,
    )
    if not address:
        raise ReportParseError(
            f"Property {property_index} is missing INPUT_ADDRESS and NORMALIZED_ADDRESS.",
            {"property_index": property_index, "warnings": warnings},
        )
    comparisons = rent_comparisons_from_fields(fields)
    rent = parse_money(fields.get("MONTHLY_RENT_USD"))
    if rent is None:
        rent = parse_money(fields.get("ESTIMATED_RENT_USD"))
        if rent is not None:
            warnings.append(f"Property {property_index} used ESTIMATED_RENT_USD because MONTHLY_RENT_USD was empty.")
    photo_urls = []
    primary = extract_urls(fields.get("PRIMARY_IMAGE_URL"))
    photo_urls.extend(primary)
    photo_urls.extend(url for url in extract_urls(fields.get("ALL_IMAGE_URLS")) if url not in photo_urls)
    photo_urls = select_single_source_image_urls(photo_urls)
    tour_urls = extract_tour_urls_from_mapping(fields)
    video_urls = extract_urls(fields.get("VIDEO_TOUR_URLS"))
    listing_url = ""
    listing_urls = extract_urls(fields.get("PRIMARY_LISTING_URL"))
    if listing_urls:
        listing_url = listing_urls[0]
    virtual_tour = tour_urls[0] if tour_urls else ""
    year_built = parse_number(fields.get("YEAR_BUILT"))
    if year_built is not None:
        year_built = int(year_built)
    mapped = {
        "title": sanitize_renter_facing_text(_title(fields, address, city)) or address,
        "address": address,
        "city": city,
        "state": state,
        "zip_code": zip_code,
        "neighborhood": sanitize_renter_facing_text(clean_value(fields.get("NEIGHBORHOOD_NAME"))),
        "rent_price": rent,
        "deposit": parse_money(fields.get("SECURITY_DEPOSIT_USD")),
        "beds": parse_number(fields.get("BEDROOMS")),
        "baths": parse_number(fields.get("BATHROOMS_TOTAL")),
        "sqft": parse_number(fields.get("LIVING_AREA_SQFT")),
        "property_type": clean_value(fields.get("PROPERTY_TYPE")),
        "year_built": year_built,
        "available_date": clean_value(fields.get("AVAILABLE_DATE")),
        "pet_policy": sanitize_renter_facing_text(_pet_policy(fields)),
        "parking": sanitize_renter_facing_text(_parking(fields)),
        "lease_term": sanitize_renter_facing_text(clean_value(fields.get("LEASE_DURATION_OPTIONS"))),
        "description": sanitize_renter_facing_text(clean_value(fields.get("LISTING_DESCRIPTION_CLEAN"))),
        "amenities": sanitize_renter_facing_list(amenity_items(fields)),
        "zillow_url": listing_url,
        "virtual_tour_url": virtual_tour,
        "virtual_tour_enabled": 1 if virtual_tour else 0,
        "photo_urls": photo_urls,
        "ai_notes": format_ai_notes(fields, warnings),
        "rent_comparisons": comparisons,
        "report_fields": {key: clean_value(fields.get(key)) for key in REPORT_KEYS},
        "warnings": warnings,
        "property_index": property_index,
        "street_view_url": (extract_urls(fields.get("STREET_VIEW_URL")) or [""])[0],
        "video_tour_urls": video_urls,
        "floor_plan_urls": extract_urls(fields.get("FLOOR_PLAN_URLS")),
        "area_hint": city,
    }
    return mapped


def parse_property_block(block, property_index):
    fields = {}
    warnings = []
    current_key = None
    for raw_line in str(block or "").splitlines():
        line = raw_line.strip()
        if not line or SECTION_RE.match(line):
            current_key = None
            continue
        match = KEY_LINE_RE.match(line)
        alias_match = None if match else ALIAS_LINE_RE.match(line)
        if match or (alias_match and is_tour_field_key(alias_match.group(1))):
            if match:
                key = match.group(1).strip()
                value = match.group(2).strip()
            else:
                key = normalize_report_key(alias_match.group(1))
                value = alias_match.group(2).strip()
            if is_tour_field_key(key):
                existing = fields.get("VIRTUAL_TOUR_3D_URLS") or ""
                incoming_urls = extract_urls(value)
                if incoming_urls and (is_empty_value(existing) or not extract_urls(existing)):
                    fields["VIRTUAL_TOUR_3D_URLS"] = " | ".join(incoming_urls)
                elif key not in fields:
                    fields[key] = value
                current_key = "VIRTUAL_TOUR_3D_URLS"
                continue
            if key in fields:
                warnings.append(f"Property {property_index} repeated key {key}; keeping the first value.")
                LOG.warning("property %s repeated key %s", property_index, key)
            else:
                fields[key] = value
            current_key = key
            continue
        if current_key:
            fields[current_key] = (fields.get(current_key) or "") + " " + line
            warnings.append(
                f"Property {property_index} field {current_key} continued onto another line and was joined."
            )
            LOG.warning("property %s field %s wrapped onto another line", property_index, current_key)
        else:
            warnings.append(f"Property {property_index} ignored unrecognized line: {line[:80]}")
            LOG.warning("property %s ignored line: %s", property_index, line[:120])
    return fields, warnings


def parse_rental_report(text, fallback_addresses=None):
    raw = strip_code_fences(text)
    diagnostics = {"warnings": [], "errors": [], "properties": []}
    if not raw:
        raise ReportParseError("The report is empty.", diagnostics)
    if BEGIN_MARK not in raw and "---PROPERTY_START" not in raw.upper():
        raise ReportParseError(
            "Could not find ===BEGIN_CALIFORNIA_RENTAL_REPORT=== or ---PROPERTY_START [N]--- blocks.",
            diagnostics,
        )
    body = raw
    begin_at = raw.find(BEGIN_MARK)
    end_at = raw.find(END_MARK)
    if begin_at >= 0:
        body = raw[begin_at + len(BEGIN_MARK) :]
        if end_at > begin_at:
            body = raw[begin_at + len(BEGIN_MARK) : end_at]
        else:
            diagnostics["warnings"].append("Report is missing ===END_CALIFORNIA_RENTAL_REPORT===.")
            LOG.warning("rental report missing END marker")
    matches = list(PROPERTY_RE.finditer(body if begin_at >= 0 else raw))
    if not matches:
        diagnostics["errors"].append("No complete ---PROPERTY_START [N]--- / ---PROPERTY_END [N]--- blocks were found.")
        raise ReportParseError(
            "No complete property blocks were found in the Florida and California rental report.",
            diagnostics,
        )
    houses = []
    fallbacks = list(fallback_addresses or [])
    for match in matches:
        index = int(match.group(1))
        block = match.group(2)
        try:
            fields, warnings = parse_property_block(block, index)
            fallback = fallbacks[index - 1] if 0 < index <= len(fallbacks) else ""
            mapped = map_report_fields(fields, fallback_address=fallback, property_index=index)
            mapped["warnings"] = list(warnings) + list(mapped.get("warnings") or [])
            diagnostics["warnings"].extend(mapped["warnings"])
            diagnostics["properties"].append(
                {
                    "index": index,
                    "address": mapped.get("address"),
                    "ok": True,
                    "warnings": mapped["warnings"],
                }
            )
            houses.append(mapped)
        except ReportParseError as exc:
            diagnostics["errors"].append(str(exc))
            diagnostics["properties"].append({"index": index, "ok": False, "error": str(exc)})
            LOG.error("failed to parse property %s: %s", index, exc)
        except Exception as exc:
            message = f"Property {index} could not be parsed: {exc}"
            diagnostics["errors"].append(message)
            diagnostics["properties"].append({"index": index, "ok": False, "error": message})
            LOG.exception("unexpected parse failure for property %s", index)
    if not houses:
        raise ReportParseError(
            "The report contained property blocks, but none could be imported.",
            diagnostics,
        )
    LOG.info("parsed rental report properties=%s warnings=%s", len(houses), len(diagnostics["warnings"]))
    return {"houses": houses, "diagnostics": diagnostics, "count": len(houses)}


def parse_json_houses(text):
    raw = str(text or "").strip()
    if not raw:
        raise ValueError("Paste JSON for one house or a list of houses.")
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        fenced = re.search(r"```(?:json)?\s*(\[.*\]|\{.*\})\s*```", raw, re.DOTALL | re.IGNORECASE)
        if fenced:
            parsed = json.loads(fenced.group(1))
        else:
            start_obj, end_obj = raw.find("{"), raw.rfind("}")
            start_arr, end_arr = raw.find("["), raw.rfind("]")
            if start_arr >= 0 and end_arr > start_arr and (start_obj < 0 or start_arr < start_obj):
                parsed = json.loads(raw[start_arr : end_arr + 1])
            elif start_obj >= 0 and end_obj > start_obj:
                parsed = json.loads(raw[start_obj : end_obj + 1])
            else:
                raise ValueError("Could not parse a Florida or California rental .txt report or house JSON from the pasted text.")
    if isinstance(parsed, list):
        return parsed
    if isinstance(parsed, dict):
        if isinstance(parsed.get("houses"), list):
            return parsed.get("houses")
        return [parsed]
    raise ValueError("Paste a house object, a list of houses, or JSON text.")
