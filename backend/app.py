"""
Openporch Homes — Flask + SQLite API.

PythonAnywhere-portable: Flask, flask-cors, and the Python standard library only.
Gemini lookups use urllib.request against the Generative Language REST API.
"""
from __future__ import annotations

import gzip
import hashlib
import hmac
import io
import ipaddress
import json
import logging
import mimetypes
import os
import re
import secrets
import smtplib
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from email.mime.text import MIMEText
from functools import wraps
from pathlib import Path
from urllib.error import HTTPError, URLError
from html import escape as html_escape
from xml.sax.saxutils import escape as xml_escape
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

from flask import Flask, Response, g, jsonify, request, send_file, send_from_directory
from flask_cors import CORS
from werkzeug.security import check_password_hash, generate_password_hash

from application_form import (
    application_payload,
    attachment_path,
    build_application_pdf,
    build_applications_zip,
    cleanup_application_files,
    default_schema,
    ensure_schema,
    extract_identity,
    legacy_columns,
    parse_submission,
    save_field_files,
    save_schema,
    validate_answers,
    validate_schema,
)
from rental_report import (
    ReportParseError,
    extract_tour_urls_from_mapping,
    house_info_prompt as build_house_info_prompt,
    is_amh_brand_text,
    load_prompt_templates,
    prompt_state_for_addresses,
    looks_like_rental_report,
    parse_json_houses,
    parse_rent_comparisons,
    parse_rental_report,
    rent_comparisons_from_fields,
    resolve_house_state,
    infer_state_from_text,
    normalize_state_code,
    sanitize_renter_facing_list,
    sanitize_renter_facing_text,
    select_single_source_image_urls,
)
from price_review import (
    AUTO_PRICE_REVIEW_KEYS,
    DEFAULT_AUTO_PRICE_REVIEW,
    apply_auto_price_review,
    coerce_auto_price_review_settings,
    normalize_auto_price_review_settings,
)
from duplicates import (
    duplicate_fields,
    find_duplicate_matches,
)
from push_ingest import (
    FORMAT_HELP,
    MAX_PUSH_BYTES,
    PUSH_FETCH_TIMEOUT,
    PUSH_SOURCE_TYPES,
    PUSH_STATUSES,
    assert_safe_fetch_url,
    decode_push_link_payload,
    extract_report_text,
    normalize_public_paste_url,
    source_label_from,
    source_url_from,
    tokens_match,
)
from image_cache import (
    content_hash,
    content_type_allows_image,
    ensure_thumbnail,
    is_local_upload_url,
    optimize_image_bytes,
    parse_thumb_width,
    sniff_image,
    thumb_dirname,
    url_hash,
    verify_image_bytes,
    write_cached_bytes,
)

BASE_DIR = Path(__file__).resolve().parent
LOG = logging.getLogger("openporch")
MAX_REPORT_BYTES = 2 * 1024 * 1024
GEMINI_TIMEOUT_SECONDS = 120
GEMINI_MAX_OUTPUT_TOKENS = 16384

HOUSE_STATUSES = ("pending", "delisted", "public")
DEFAULT_LEASE_TERM = "1 year"
UNSPECIFIED_LEASE_TERMS = {"", "n/a", "na", "none", "null", "nil", "-", "—", "unspecified"}
APPLICATION_STATUSES = ("new", "reviewing", "approved", "declined")
HOUSE_FIELDS = (
    "title",
    "address",
    "city",
    "state",
    "zip_code",
    "neighborhood",
    "rent_price",
    "deposit",
    "beds",
    "baths",
    "sqft",
    "property_type",
    "year_built",
    "available_date",
    "pet_policy",
    "parking",
    "lease_term",
    "description",
    "amenities",
    "zillow_url",
    "virtual_tour_url",
    "ai_notes",
    "status",
)
NUMERIC_FIELDS = {"rent_price", "deposit", "beds", "baths", "sqft", "year_built"}
SETTING_KEYS = (
    "brand_name",
    "tagline",
    "agent_name",
    "email",
    "phone",
    "office_address",
    "hours",
    "license_note",
    "hero_headline",
    "hero_subcopy",
    "about_copy",
    "homepage_showcase_mode",
    "website_theme",
    "holiday_promo_banner",
)
NOTIFY_KEYS = (
    "notify_visit",
    "notify_house_view",
    "notify_phone_view",
    "notify_application",
    "notify_signup",
)
ADMIN_SETTING_KEYS = SETTING_KEYS + NOTIFY_KEYS + AUTO_PRICE_REVIEW_KEYS + (
    "discord_webhook_url",
    "signup_verification_mode",
)
PUBLIC_SETTING_KEYS = SETTING_KEYS + ("signup_verification_mode", "homepage_showcase_mode")
WEBSITE_THEMES = ("default", "christmas")
SITE_SETTING_KEYS = ("website_theme", "holiday_promo_banner")
PUSH_SITE_SETTING_KEYS = ("ai_push_token", "ai_push_enabled")
PERSISTED_SITE_SETTING_KEYS = SITE_SETTING_KEYS + AUTO_PRICE_REVIEW_KEYS + PUSH_SITE_SETTING_KEYS
DEFAULT_PHONE = "(442) 439-3098"
DEFAULT_OFFICE_ADDRESS = "Carmel-by-the-Sea, CA 93921 (Online Leasing Office — By Appointment)"
PLACEHOLDER_PHONES = {"", "Available on request"}
PLACEHOLDER_ADDRESSES = {"", "California", "Florida", "Florida and California"}
DEFAULT_SETTINGS = {
    "brand_name": "Openporch Homes",
    "tagline": "Florida and California rentals, listed with care.",
    "agent_name": "Openporch Homes",
    "email": "hello@openporchhomes.com",
    "phone": DEFAULT_PHONE,
    "office_address": DEFAULT_OFFICE_ADDRESS,
    "hours": "Monday–Saturday, 9:00 a.m. – 6:00 p.m. PT",
    "license_note": "Ask the office for current California and Florida licensing details.",
    "hero_headline": "Find a Florida or California rental that feels like home.",
    "hero_subcopy": "Browse available homes, save favorites, apply online, and chat with an agent.",
    "about_copy": "Openporch Homes helps renters find residential homes across Florida and California. Browse available homes, save favorites, apply online, and chat with an agent.",
    "discord_webhook_url": "",
    "notify_visit": "1",
    "notify_house_view": "1",
    "notify_phone_view": "1",
    "notify_application": "1",
    "notify_signup": "1",
    "signup_verification_mode": "robot",
    "homepage_showcase_mode": "standard",
    "website_theme": "default",
    "holiday_promo_banner": "1",
    **DEFAULT_AUTO_PRICE_REVIEW,
    "ai_push_token": "",
    "ai_push_enabled": "1",
    "admin_password_hash": "",
}
GEO_TIMEOUT = 2.5
GEMINI_BACKOFF = (2, 5, 10)
MAX_IMAGE_BYTES = 8 * 1024 * 1024
IMAGE_TIMEOUT = 12
MAX_HOUSE_IMAGES = 40
IMAGE_CACHE_WORKERS = 8
IMAGE_CACHE_INLINE_LIMIT = 48
IMAGE_DOWNLOAD_RETRIES = 2
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)
TOKEN_TTL_SECONDS = 7 * 24 * 60 * 60
SAFE_FILENAME = re.compile(r"^[A-Za-z0-9._-]+$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PBKDF2_ITERATIONS = 200_000
ROBOT_WORDS = ("OPENPORCH", "PROTECT", "SECURE", "VERIFY", "RENTAL", "HOMES")
ROBOT_TTL_SECONDS = 600
EMAIL_CODE_TTL_SECONDS = 30 * 60
EMAIL_RESEND_COOLDOWN = 60
EMAIL_MAX_ATTEMPTS = 8
EMAIL_LOCK_SECONDS = 15 * 60
VISIT_RATE_SECONDS = 15 * 60
WAT = timezone(timedelta(hours=1))
BOT_UA_RE = re.compile(
    r"bot|crawl|spider|slurp|bingpreview|facebookexternalhit|embedly|quora link preview|"
    r"whatsapp|telegrambot|preview|wget|curl|python-requests|httpclient",
    re.I,
)


def default_lease_term(value):
    text = "" if value is None else str(value).strip()
    if text.lower() in UNSPECIFIED_LEASE_TERMS:
        return DEFAULT_LEASE_TERM
    return text


def utc_now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def wat_now():
    return datetime.now(WAT).strftime("%Y-%m-%d %H:%M:%S WAT")


def hash_password(password):
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        str(password).encode("utf-8"),
        salt.encode("utf-8"),
        PBKDF2_ITERATIONS,
    ).hex()
    return f"{salt}${digest}"


def verify_password_hash(password, stored):
    if not stored or "$" not in stored:
        return False
    salt, digest = stored.split("$", 1)
    expected = hashlib.pbkdf2_hmac(
        "sha256",
        str(password).encode("utf-8"),
        salt.encode("utf-8"),
        PBKDF2_ITERATIONS,
    ).hex()
    return hmac.compare_digest(expected, digest)


def passwords_match(given, expected):
    if not given or not expected:
        return False
    if len(given) != len(expected):
        return False
    return hmac.compare_digest(given, expected)


def _clean_text(value, limit=240):
    text = "" if value is None else str(value)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    text = text.replace("@everyone", "@\u200beveryone").replace("@here", "@\u200bhere")
    text = text.replace("<@", "<\u200b@")
    return text.strip()[:limit]


def _discord_post(webhook_url, payload):
    body = dict(payload or {})
    body.setdefault("allowed_mentions", {"parse": []})
    data = json.dumps(body).encode("utf-8")
    req = Request(
        webhook_url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "User-Agent": "OpenporchHomes/1.0",
        },
    )
    with urlopen(req, timeout=8) as resp:
        return getattr(resp, "status", 204), resp.read()


def is_bot_user_agent(user_agent):
    text = (user_agent or "").strip()
    if not text:
        return True
    return bool(BOT_UA_RE.search(text))


def describe_client(user_agent):
    ua = user_agent or ""
    browser = "Unknown browser"
    if "Edg/" in ua:
        browser = "Edge"
    elif "Chrome/" in ua and "Chromium" not in ua:
        browser = "Chrome"
    elif "Firefox/" in ua:
        browser = "Firefox"
    elif "Safari/" in ua and "Chrome/" not in ua:
        browser = "Safari"
    device = "Desktop"
    if re.search(r"Mobile|Android|iPhone|iPad", ua, re.I):
        device = "Mobile"
    return f"{browser} · {device}"


def setting_enabled(value):
    return str(value or "").strip().lower() not in {"0", "false", "off", "no", ""}


def normalize_website_theme(value):
    theme = as_text(value).lower()
    if theme not in WEBSITE_THEMES:
        raise ValueError("website_theme must be default or christmas.")
    return theme


def normalize_flag(value):
    if value in {True, 1, "1", "true", "on", "yes"}:
        return "1"
    if value in {False, 0, "0", "false", "off", "no", ""}:
        return "0"
    return "1" if setting_enabled(value) else "0"


def send_email(to_email, subject, body):
    sender = os.environ.get("MAIL_SENDER") or "Openporch Homes <hello@openporchhomes.com>"
    resend_key = os.environ.get("RESEND_API_KEY") or ""
    brevo_key = os.environ.get("BREVO_API_KEY") or ""
    if resend_key:
        payload = {
            "from": sender,
            "to": [to_email],
            "subject": subject,
            "text": body,
        }
        req = Request(
            "https://api.resend.com/emails",
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": f"Bearer {resend_key}",
                "Content-Type": "application/json",
            },
        )
        with urlopen(req, timeout=12) as resp:
            resp.read()
        return True, None
    if brevo_key:
        from_email = sender
        from_name = "Openporch Homes"
        if "<" in sender and ">" in sender:
            from_name = sender.split("<", 1)[0].strip() or from_name
            from_email = sender.split("<", 1)[1].split(">", 1)[0].strip()
        payload = {
            "sender": {"name": from_name, "email": from_email},
            "to": [{"email": to_email}],
            "subject": subject,
            "textContent": body,
        }
        req = Request(
            "https://api.brevo.com/v3/smtp/email",
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "api-key": brevo_key,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        with urlopen(req, timeout=12) as resp:
            resp.read()
        return True, None
    host = os.environ.get("SMTP_HOST") or ""
    if host:
        port = int(os.environ.get("SMTP_PORT") or "587")
        user = os.environ.get("SMTP_USER") or ""
        password = os.environ.get("SMTP_PASSWORD") or ""
        message = MIMEText(body, "plain", "utf-8")
        message["Subject"] = subject
        from_addr = sender if "@" in sender and "<" not in sender else "hello@openporchhomes.com"
        message["From"] = sender
        message["To"] = to_email
        with smtplib.SMTP(host, port, timeout=12) as smtp:
            smtp.ehlo()
            if port != 25:
                try:
                    smtp.starttls()
                    smtp.ehlo()
                except smtplib.SMTPException:
                    pass
            if user:
                smtp.login(user, password)
            smtp.sendmail(from_addr, [to_email], message.as_string())
        return True, None
    return False, "No mail provider is configured. Set RESEND_API_KEY, BREVO_API_KEY, or SMTP_HOST."


def load_dotenv(path):
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def env_path(name, default):
    value = os.environ.get(name)
    return Path(value) if value else Path(default)


def local_listing_photos(photos, include_private=False):
    cleaned = []
    for photo in photos or []:
        if not isinstance(photo, dict):
            continue
        url = photo.get("url") or ""
        if not is_local_upload_url(url):
            continue
        item = dict(photo)
        if not include_private:
            item.pop("source_url", None)
            item.pop("url_hash", None)
            item.pop("content_hash", None)
        cleaned.append(item)
    return cleaned


def configure_logging():
    if LOG.handlers:
        return
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    LOG.addHandler(handler)
    LOG.setLevel((os.environ.get("LOG_LEVEL") or "INFO").upper())
    LOG.propagate = False
    report_log = logging.getLogger("openporch.rental_report")
    if not report_log.handlers:
        report_log.addHandler(handler)
        report_log.setLevel(LOG.level)
        report_log.propagate = False


def redact_secrets(text):
    cleaned = str(text or "")
    cleaned = re.sub(r"(?i)(api[_-]?key|x-goog-api-key|authorization|bearer)\s*[:=]\s*\S+", r"\1=REDACTED", cleaned)
    cleaned = re.sub(r"AIza[0-9A-Za-z\-_]{8,}", "REDACTED", cleaned)
    return cleaned


def mask_api_key(value):
    key = str(value or "")
    if len(key) >= 8:
        return f"{key[:4]}…{key[-4:]}"
    if len(key) >= 4:
        return "••••" + key[-4:]
    return "••••"


def parse_env_gemini_keys(single="", multi=""):
    ordered = []
    seen = set()

    def add(value):
        item = str(value or "").strip()
        if item and item not in seen:
            seen.add(item)
            ordered.append(item)

    add(single)
    for part in str(multi or "").split(","):
        add(part)
    return ordered


def is_gemini_quota_error(status, body):
    if status == 429:
        return True
    text = str(body or "").lower()
    if "resource_exhausted" in text:
        return True
    if "quota" in text and any(token in text for token in ("exceed", "exhaust", "limit", "deplet")):
        return True
    if "rate limit" in text or "ratelimit" in text or "too many requests" in text:
        return True
    return False


def summarize_upstream_error(body):
    text = redact_secrets(body)
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            error = parsed.get("error")
            if isinstance(error, dict) and error.get("message"):
                return redact_secrets(error.get("message"))[:500]
            if isinstance(error, str) and error.strip():
                return redact_secrets(error)[:500]
    except (TypeError, ValueError, json.JSONDecodeError):
        pass
    return text[:500] or "Upstream AI provider request failed."


def parse_json_payload(text):
    if text is None:
        raise ValueError("Empty model response")
    raw = str(text).strip()
    if not raw:
        raise ValueError("Empty model response")
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    fenced = re.search(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", raw, re.DOTALL | re.IGNORECASE)
    if fenced:
        return json.loads(fenced.group(1))
    start_obj, end_obj = raw.find("{"), raw.rfind("}")
    start_arr, end_arr = raw.find("["), raw.rfind("]")
    if start_arr >= 0 and end_arr > start_arr and (start_obj < 0 or start_arr < start_obj):
        return json.loads(raw[start_arr : end_arr + 1])
    if start_obj >= 0 and end_obj > start_obj:
        return json.loads(raw[start_obj : end_obj + 1])
    raise ValueError("Could not parse JSON from model response")


def as_number(value):
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    text = str(value).strip().replace(",", "").replace("$", "")
    if not text:
        return None
    try:
        number = float(text)
    except ValueError:
        match = re.search(r"-?\d+(?:\.\d+)?", text)
        if not match:
            return None
        number = float(match.group(0))
    if number.is_integer():
        return int(number)
    return number


def as_text(value):
    if value is None:
        return ""
    if isinstance(value, (list, dict)):
        return json.dumps(value)
    return str(value).strip()


def as_amenities(value):
    if value is None or value == "":
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    return [str(item).strip() for item in parsed if str(item).strip()]
            except json.JSONDecodeError:
                pass
        return [part.strip() for part in re.split(r"[,;\n]", text) if part.strip()]
    return []


def as_url_list(value):
    if not value:
        return []
    if isinstance(value, str):
        value = re.split(r"[\s,]+", value.strip())
    urls = []
    for item in value:
        url = str(item).strip()
        if url.startswith("http://") or url.startswith("https://"):
            urls.append(url)
    return urls


def normalize_photos(photos, cover_id=""):
    items = [dict(item) for item in (photos or []) if isinstance(item, dict)]
    if cover_id:
        items.sort(key=lambda item: 0 if item.get("id") == cover_id else 1)
    for index, item in enumerate(items):
        item["cover"] = index == 0
    return items


EMPTY_TOUR_VALUES = {"", "n/a", "na", "none", "null", "nil", "-", "—"}


def clean_virtual_tour_url(value):
    text = as_text(value)
    if text.lower() in EMPTY_TOUR_VALUES:
        return ""
    if text.startswith("http://") or text.startswith("https://"):
        return text
    return ""


def tour_flag_enabled(value, url):
    if not url:
        return 0
    if value is None:
        return 1
    if isinstance(value, bool):
        return 1 if value else 0
    return 1 if str(value).strip().lower() in {"1", "true", "yes", "on"} else 0


def pet_friendly(policy):
    text = (policy or "").lower()
    if not text:
        return False
    if any(token in text for token in ("no pet", "not allowed", "pets not", "no dogs", "no cats")):
        return False
    return any(token in text for token in ("pet", "dog", "cat", "allowed", "welcome", "ok", "friendly"))


def public_listing_url(value, public=False):
    url = as_text(value)
    if public and is_amh_brand_text(url):
        return ""
    return url


def public_house(row, include_private=False):
    photos = local_listing_photos(normalize_photos(json.loads(row["photos"] or "[]")), include_private=include_private)
    amenities = sanitize_renter_facing_list(json.loads(row["amenities"] or "[]"))
    cache_status = (
        row["image_cache_status"]
        if "image_cache_status" in row.keys() and row["image_cache_status"]
        else ("ready" if photos else "none")
    )
    data = {
        "id": row["id"],
        "title": sanitize_renter_facing_text(row["title"]) or row["address"],
        "address": row["address"],
        "city": row["city"],
        "state": row["state"],
        "zip_code": row["zip_code"],
        "neighborhood": sanitize_renter_facing_text(row["neighborhood"]),
        "rent_price": row["rent_price"],
        "deposit": row["deposit"],
        "beds": row["beds"],
        "baths": row["baths"],
        "sqft": row["sqft"],
        "property_type": row["property_type"],
        "year_built": row["year_built"],
        "available_date": row["available_date"],
        "pet_policy": sanitize_renter_facing_text(row["pet_policy"]),
        "parking": sanitize_renter_facing_text(row["parking"]),
        "lease_term": sanitize_renter_facing_text(row["lease_term"]),
        "description": sanitize_renter_facing_text(row["description"]),
        "amenities": amenities,
        "zillow_url": public_listing_url(row["zillow_url"], public=not include_private),
        "virtual_tour_url": clean_virtual_tour_url(row["virtual_tour_url"]),
        "photos": photos,
        "cover_url": next((p.get("url") for p in photos if p.get("cover")), photos[0]["url"] if photos else ""),
        "photo_count": len(photos),
        "no_images_found": (not photos) and cache_status != "caching",
        "image_cache_status": cache_status,
        "status": row["status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "pet_friendly": pet_friendly(row["pet_policy"]),
        "has_virtual_tour": bool(clean_virtual_tour_url(row["virtual_tour_url"])) and bool(
            row["virtual_tour_enabled"] if "virtual_tour_enabled" in row.keys() else clean_virtual_tour_url(row["virtual_tour_url"])
        ),
        "is_new": _is_new(row["created_at"]),
        "featured": "Featured" in amenities,
        "area": area_for_house(row["city"], row["neighborhood"], row["state"]),
        "view_count": int(row["view_count"] or 0) if "view_count" in row.keys() else 0,
        "rent_comparisons": parse_rent_comparisons(
            row["rent_comparisons_json"] if "rent_comparisons_json" in row.keys() else "[]"
        ),
    }
    if include_private:
        data["ai_notes"] = row["ai_notes"]
        data["photo_urls"] = json.loads(row["photo_urls"] or "[]")
        data["virtual_tour_enabled"] = bool(data["has_virtual_tour"])
        base_rent = row["price_review_base_rent"] if "price_review_base_rent" in row.keys() else None
        adjustment = row["price_review_adjustment"] if "price_review_adjustment" in row.keys() else None
        data["price_review_base_rent"] = base_rent
        data["price_review_adjustment"] = adjustment
        data["price_review_applied"] = adjustment not in (None, "", 0, 0.0)
    return data


PUBLIC_LIST_FIELDS = (
    "id",
    "title",
    "address",
    "city",
    "state",
    "zip_code",
    "neighborhood",
    "rent_price",
    "beds",
    "baths",
    "sqft",
    "property_type",
    "cover_url",
    "photo_count",
    "no_images_found",
    "virtual_tour_url",
    "has_virtual_tour",
    "pet_friendly",
    "is_new",
    "featured",
    "area",
    "view_count",
    "status",
    "created_at",
)
ADMIN_LIST_FIELDS = PUBLIC_LIST_FIELDS + (
    "updated_at",
    "image_cache_status",
    "price_review_base_rent",
    "price_review_adjustment",
    "price_review_applied",
    "is_duplicate",
    "duplicate_warning",
    "duplicate_lists",
    "matches",
    "existing_matches",
)


def compact_house(house, admin=False):
    fields = ADMIN_LIST_FIELDS if admin else PUBLIC_LIST_FIELDS
    data = {field: house.get(field) for field in fields}
    if data.get("photo_count") is None:
        photos = house.get("photos") or []
        data["photo_count"] = len(photos)
        if not data.get("cover_url") and photos:
            data["cover_url"] = photos[0].get("url") or ""
        data["no_images_found"] = (not photos) and house.get("image_cache_status") != "caching"
    return data


def request_wants_full_houses():
    full = as_text(request.args.get("full")).lower()
    if full in {"1", "true", "yes"}:
        return True
    compact = as_text(request.args.get("compact") or request.args.get("summary")).lower()
    if compact in {"0", "false", "no"}:
        return True
    return False


RENTAL_AREAS = (
    {"id": "miami", "name": "Miami", "state": "FL", "cities": ("Miami", "Miami Beach", "Coral Gables", "Hialeah", "Doral")},
    {"id": "orlando", "name": "Orlando", "state": "FL", "cities": ("Orlando", "Kissimmee", "Winter Park")},
    {"id": "tampa", "name": "Tampa", "state": "FL", "cities": ("Tampa", "St. Petersburg", "Saint Petersburg", "Clearwater", "Brandon")},
    {"id": "jacksonville", "name": "Jacksonville", "state": "FL", "cities": ("Jacksonville", "Jacksonville Beach", "St. Augustine", "Saint Augustine")},
    {"id": "fort-lauderdale", "name": "Fort Lauderdale", "state": "FL", "cities": ("Fort Lauderdale", "Hollywood", "Pompano Beach", "Plantation")},
    {"id": "west-palm-beach", "name": "West Palm Beach", "state": "FL", "cities": ("West Palm Beach", "Boca Raton", "Jupiter", "Delray Beach")},
    {"id": "naples-sarasota", "name": "Naples / Sarasota", "state": "FL", "cities": ("Naples", "Sarasota", "Fort Myers", "Bradenton")},
    {"id": "los-angeles", "name": "Los Angeles", "state": "CA", "cities": ("Los Angeles", "Pasadena", "Santa Monica", "Long Beach")},
    {"id": "bay-area", "name": "San Francisco / Bay Area", "state": "CA", "cities": ("San Francisco", "Oakland", "Berkeley")},
    {"id": "san-diego", "name": "San Diego", "state": "CA", "cities": ("San Diego",)},
    {"id": "orange-county", "name": "Orange County", "state": "CA", "cities": ("Irvine", "Newport Beach", "Anaheim", "Costa Mesa", "Huntington Beach")},
    {"id": "sacramento", "name": "Sacramento", "state": "CA", "cities": ("Sacramento",)},
    {"id": "santa-barbara", "name": "Santa Barbara", "state": "CA", "cities": ("Santa Barbara",)},
    {"id": "silicon-valley", "name": "Silicon Valley / San Jose", "state": "CA", "cities": ("San Jose", "Palo Alto", "Mountain View", "Sunnyvale", "Cupertino")},
    {"id": "palm-springs", "name": "Palm Springs", "state": "CA", "cities": ("Palm Springs", "Palm Desert", "Cathedral City")},
    {"id": "fresno", "name": "Fresno", "state": "CA", "cities": ("Fresno", "Clovis")},
    {"id": "inland-empire", "name": "Inland Empire", "state": "CA", "cities": ("Riverside", "San Bernardino", "Ontario", "Rancho Cucamonga")},
)
CALIFORNIA_AREAS = RENTAL_AREAS


def area_for_house(city, neighborhood="", state=""):
    hay = f"{city or ''} {neighborhood or ''}".lower()
    wanted = normalize_state_code(state)
    if wanted not in {"CA", "FL"}:
        wanted = infer_state_from_text(state) or infer_state_from_text(f"{city or ''} {neighborhood or ''}")
    for area in RENTAL_AREAS:
        area_state = area.get("state") or ""
        if wanted in {"CA", "FL"} and area_state and area_state != wanted:
            continue
        if any(item.lower() in hay for item in area["cities"]):
            return area["id"]
    return ""


def load_site_design():
    path = BASE_DIR / "site_design.json"
    fallback = {"areas": [dict(area, cities=list(area["cities"])) for area in RENTAL_AREAS]}
    if not path.exists():
        return fallback
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return fallback


def _is_new(created_at):
    try:
        created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        age = datetime.now(timezone.utc) - created
        return age.total_seconds() < 14 * 24 * 60 * 60
    except (TypeError, ValueError):
        return False


def create_app(test_config=None):
    load_dotenv(BASE_DIR / ".env")
    configure_logging()
    app = Flask(__name__)
    data_dir = env_path("DATA_DIR", BASE_DIR / "data")
    upload_dir = env_path("UPLOAD_DIR", BASE_DIR / "uploads")
    app.config.update(
        DATA_DIR=data_dir,
        UPLOAD_DIR=upload_dir,
        DATABASE=data_dir / "pcr.db",
        SECRET_KEY=os.environ.get("SECRET_KEY") or "",
        ADMIN_PASSWORD=os.environ.get("ADMIN_PASSWORD") or "",
        GEMINI_API_KEY=os.environ.get("GEMINI_API_KEY") or "",
        GEMINI_API_KEYS=os.environ.get("GEMINI_API_KEYS") or "",
        GEMINI_MODEL=os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite",
        GEMINI_FALLBACK_MODEL=os.environ.get("GEMINI_FALLBACK_MODEL") or "gemini-3.1-flash-lite",
        GEMINI_DAILY_CAP=int(os.environ.get("GEMINI_DAILY_CAP") or "200"),
        GEMINI_PACE_SECONDS=float(os.environ.get("GEMINI_PACE_SECONDS") or "0.4"),
        GEMINI_TIMEOUT_SECONDS=int(os.environ.get("GEMINI_TIMEOUT_SECONDS") or str(GEMINI_TIMEOUT_SECONDS)),
        GEMINI_MAX_OUTPUT_TOKENS=int(os.environ.get("GEMINI_MAX_OUTPUT_TOKENS") or str(GEMINI_MAX_OUTPUT_TOKENS)),
        CORS_ORIGINS=os.environ.get("CORS_ORIGINS") or "*",
        PUBLIC_SITE_URL=(os.environ.get("PUBLIC_SITE_URL") or "https://openporch.homes/").rstrip("/") + "/",
        PUBLIC_API_URL=(os.environ.get("PUBLIC_API_URL") or "").rstrip("/"),
        TESTING=False,
        IMAGE_CACHE_WORKERS=int(os.environ.get("IMAGE_CACHE_WORKERS") or str(IMAGE_CACHE_WORKERS)),
        IMAGE_CACHE_INLINE_LIMIT=int(os.environ.get("IMAGE_CACHE_INLINE_LIMIT") or str(IMAGE_CACHE_INLINE_LIMIT)),
        IMAGE_CACHE_ASYNC=os.environ.get("IMAGE_CACHE_ASYNC") == "1",
        IMAGE_CACHE_SYNC=os.environ.get("IMAGE_CACHE_SYNC") == "1",
        MAX_CONTENT_LENGTH=max(MAX_REPORT_BYTES + (MAX_IMAGE_BYTES * 4), 64 * 1024 * 1024),
    )
    if test_config:
        app.config.update(test_config)

    Path(app.config["DATA_DIR"]).mkdir(parents=True, exist_ok=True)
    Path(app.config["UPLOAD_DIR"]).mkdir(parents=True, exist_ok=True)
    if not app.config["SECRET_KEY"]:
        secret_file = Path(app.config["DATA_DIR"]) / ".secret_key"
        if secret_file.exists():
            app.config["SECRET_KEY"] = secret_file.read_text(encoding="utf-8").strip()
        else:
            app.config["SECRET_KEY"] = secrets.token_hex(32)
            secret_file.write_text(app.config["SECRET_KEY"], encoding="utf-8")
            try:
                os.chmod(secret_file, 0o600)
            except OSError:
                pass

    origins = app.config["CORS_ORIGINS"]
    if origins.strip() == "*":
        CORS(app, resources={r"/api/*": {"origins": "*"}})
    else:
        allowed = [item.strip() for item in origins.split(",") if item.strip()]
        CORS(app, resources={r"/api/*": {"origins": allowed}})

    app.secret_key = app.config["SECRET_KEY"]

    COMPRESSIBLE_MIMES = (
        "application/json",
        "application/javascript",
        "application/xml",
        "image/svg+xml",
        "text/css",
        "text/html",
        "text/plain",
        "text/xml",
    )
    UPLOAD_CACHE_CONTROL = "public, max-age=31536000, immutable"

    def mime_is_compressible(mimetype):
        mime = (mimetype or "").split(";")[0].strip().lower()
        if mime.startswith("text/"):
            return True
        return mime in COMPRESSIBLE_MIMES

    @app.after_request
    def compress_text_response(response):
        accept = (request.headers.get("Accept-Encoding") or "").lower()
        vary = response.headers.get("Vary")
        if not vary:
            response.headers["Vary"] = "Accept-Encoding"
        elif "accept-encoding" not in vary.lower():
            response.headers["Vary"] = vary + ", Accept-Encoding"
        if "gzip" not in accept:
            return response
        if response.direct_passthrough or response.status_code < 200 or response.status_code in {204, 304}:
            return response
        if response.headers.get("Content-Encoding"):
            return response
        if not mime_is_compressible(response.mimetype):
            return response
        payload = response.get_data()
        if not payload or len(payload) < 256:
            return response
        compressed = gzip.compress(payload, compresslevel=6)
        if len(compressed) >= len(payload):
            return response
        response.set_data(compressed)
        response.headers["Content-Encoding"] = "gzip"
        response.headers["Content-Length"] = str(len(compressed))
        return response

    def upload_etag(token):
        return '"' + str(token) + '"'

    def maybe_not_modified(etag):
        incoming = request.headers.get("If-None-Match") or ""
        if not incoming:
            return None
        candidates = {part.strip() for part in incoming.split(",") if part.strip()}
        bare = etag.strip('"')
        if etag in candidates or bare in candidates or ("W/" + etag) in candidates:
            response = Response(status=304)
            response.headers["ETag"] = etag
            response.headers["Cache-Control"] = UPLOAD_CACHE_CONTROL
            return response
        return None

    def send_cached_upload(path, mime, etag_token):
        etag = upload_etag(etag_token)
        cached = maybe_not_modified(etag)
        if cached:
            return cached
        response = send_file(
            path,
            mimetype=mime,
            conditional=False,
            etag=False,
            max_age=31536000,
            download_name=Path(path).name,
        )
        response.headers["Cache-Control"] = UPLOAD_CACHE_CONTROL
        response.headers["ETag"] = etag
        response.headers["Accept-Ranges"] = "bytes"
        return response

    def guess_upload_mime(filename):
        mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        if mime == "application/octet-stream":
            suffix = Path(filename).suffix.lower()
            mime = {
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".png": "image/png",
                ".gif": "image/gif",
                ".webp": "image/webp",
            }.get(suffix, mime)
        return mime

    def list_houses_payload(houses, admin=False):
        if request_wants_full_houses():
            return houses
        return [compact_house(house, admin=admin) for house in houses]

    def db():
        if "db" not in g:
            conn = sqlite3.connect(app.config["DATABASE"], timeout=30)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 5000")
            g.db = conn
        return g.db

    @app.teardown_appcontext
    def close_db(_exc):
        conn = g.pop("db", None)
        if conn is not None:
            conn.close()

    def init_db():
        conn = sqlite3.connect(app.config["DATABASE"], timeout=30)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS houses (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL DEFAULT '',
                address TEXT NOT NULL DEFAULT '',
                city TEXT NOT NULL DEFAULT '',
                state TEXT NOT NULL DEFAULT 'CA',
                zip_code TEXT NOT NULL DEFAULT '',
                neighborhood TEXT NOT NULL DEFAULT '',
                rent_price REAL,
                deposit REAL,
                beds REAL,
                baths REAL,
                sqft REAL,
                property_type TEXT NOT NULL DEFAULT '',
                year_built INTEGER,
                available_date TEXT NOT NULL DEFAULT '',
                pet_policy TEXT NOT NULL DEFAULT '',
                parking TEXT NOT NULL DEFAULT '',
                lease_term TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                amenities TEXT NOT NULL DEFAULT '[]',
                zillow_url TEXT NOT NULL DEFAULT '',
                virtual_tour_url TEXT NOT NULL DEFAULT '',
                virtual_tour_enabled INTEGER NOT NULL DEFAULT 0,
                photos TEXT NOT NULL DEFAULT '[]',
                photo_urls TEXT NOT NULL DEFAULT '[]',
                ai_notes TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                view_count INTEGER NOT NULL DEFAULT 0,
                rent_comparisons_json TEXT NOT NULL DEFAULT '[]',
                price_review_base_rent REAL,
                price_review_adjustment REAL,
                image_cache_status TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS applications (
                id TEXT PRIMARY KEY,
                reference_id TEXT NOT NULL UNIQUE,
                house_id TEXT,
                full_name TEXT NOT NULL,
                email TEXT NOT NULL,
                phone TEXT NOT NULL,
                move_in_date TEXT NOT NULL DEFAULT '',
                lease_term TEXT NOT NULL DEFAULT '',
                occupants INTEGER,
                pets_details TEXT NOT NULL DEFAULT '',
                employment TEXT NOT NULL DEFAULT '',
                monthly_income TEXT NOT NULL DEFAULT '',
                current_address TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'new',
                admin_notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                answers_json TEXT NOT NULL DEFAULT '{}',
                attachments_json TEXT NOT NULL DEFAULT '[]',
                form_snapshot_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE TABLE IF NOT EXISTS application_form_schema (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                schema_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chat_threads (
                id TEXT PRIMARY KEY,
                token TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL DEFAULT '',
                email TEXT NOT NULL DEFAULT '',
                house_id TEXT,
                status TEXT NOT NULL DEFAULT 'open',
                unread_admin INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chat_messages (
                id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                sender TEXT NOT NULL,
                body TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(thread_id) REFERENCES chat_threads(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS site_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS gemini_usage (
                day TEXT PRIMARY KEY,
                calls INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS gemini_api_keys (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                label TEXT,
                api_key TEXT NOT NULL UNIQUE,
                position INTEGER NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 0,
                quota_exhausted_at TEXT,
                last_error TEXT,
                last_used_at TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS renters (
                id TEXT PRIMARY KEY,
                full_name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                phone TEXT NOT NULL DEFAULT '',
                move_in_date TEXT NOT NULL DEFAULT '',
                email_verified INTEGER NOT NULL DEFAULT 0,
                verification_code TEXT NOT NULL DEFAULT '',
                verification_sent_at TEXT NOT NULL DEFAULT '',
                verification_attempts INTEGER NOT NULL DEFAULT 0,
                verification_locked_until TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS robot_challenges (
                id TEXT PRIMARY KEY,
                answer TEXT NOT NULL,
                expires_at INTEGER NOT NULL,
                used INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS visit_alerts (
                ip TEXT PRIMARY KEY,
                last_alert_at REAL NOT NULL DEFAULT 0,
                last_renter_id TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS saved_houses (
                user_id TEXT NOT NULL,
                house_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (user_id, house_id)
            );
            CREATE TABLE IF NOT EXISTS revoked_tokens (
                token_hash TEXT PRIMARY KEY,
                expires_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS push_requests (
                id TEXT PRIMARY KEY,
                source_type TEXT NOT NULL DEFAULT 'ai_webhook',
                source_label TEXT NOT NULL DEFAULT '',
                source_url TEXT NOT NULL DEFAULT '',
                raw_text TEXT NOT NULL DEFAULT '',
                parsed_summary_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'pending',
                imported_house_ids_json TEXT NOT NULL DEFAULT '[]',
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                decided_at TEXT NOT NULL DEFAULT ''
            );
            """
        )
        for key, value in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                (key, value),
            )
        for key in PERSISTED_SITE_SETTING_KEYS:
            stored = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            value = stored[0] if stored and stored[0] not in (None, "") else DEFAULT_SETTINGS[key]
            if key == "website_theme" and value not in WEBSITE_THEMES:
                value = DEFAULT_SETTINGS[key]
            if key == "holiday_promo_banner":
                value = normalize_flag(value)
            if key == "ai_push_enabled":
                value = normalize_flag(value if value not in (None, "") else "1")
            conn.execute(
                "INSERT OR IGNORE INTO site_settings(key, value) VALUES (?, ?)",
                (key, value),
            )
            conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
        stored_review = {
            key: (
                conn.execute("SELECT value FROM site_settings WHERE key = ?", (key,)).fetchone() or [DEFAULT_SETTINGS[key]]
            )[0]
            for key in AUTO_PRICE_REVIEW_KEYS
        }
        normalized_review = coerce_auto_price_review_settings(stored_review)
        for key, value in normalized_review.items():
            conn.execute(
                "INSERT INTO site_settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
            conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
        phone_row = conn.execute("SELECT value FROM settings WHERE key = 'phone'").fetchone()
        if phone_row and (phone_row[0] or "") in PLACEHOLDER_PHONES:
            conn.execute("UPDATE settings SET value = ? WHERE key = 'phone'", (DEFAULT_PHONE,))
        address_row = conn.execute("SELECT value FROM settings WHERE key = 'office_address'").fetchone()
        if address_row and (address_row[0] or "") in PLACEHOLDER_ADDRESSES:
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'office_address'",
                (DEFAULT_OFFICE_ADDRESS,),
            )
        about_row = conn.execute("SELECT value FROM settings WHERE key = 'about_copy'").fetchone()
        old_about_values = {
            "Openporch Homes helps renters find residential homes across California. Every listing is reviewed before it appears on this site.",
            "Openporch Homes helps renters find residential homes across California. Browse available homes, save favorites, apply online, and chat with an agent.",
        }
        if about_row and (about_row[0] or "") in old_about_values:
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'about_copy'",
                (DEFAULT_SETTINGS["about_copy"],),
            )
        legacy_defaults = {
            "tagline": "California rentals, listed with care.",
            "hero_headline": "Find a California rental that feels like home.",
            "license_note": "Ask the office for current California DRE licensing details.",
        }
        for key, old_value in legacy_defaults.items():
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            if row and (row[0] or "") == old_value:
                conn.execute(
                    "UPDATE settings SET value = ? WHERE key = ?",
                    (DEFAULT_SETTINGS[key], key),
                )
        columns = [item[1] for item in conn.execute("PRAGMA table_info(houses)").fetchall()]
        if "view_count" not in columns:
            conn.execute("ALTER TABLE houses ADD COLUMN view_count INTEGER NOT NULL DEFAULT 0")
        if "virtual_tour_enabled" not in columns:
            conn.execute("ALTER TABLE houses ADD COLUMN virtual_tour_enabled INTEGER NOT NULL DEFAULT 0")
            conn.execute(
                """
                UPDATE houses
                SET virtual_tour_enabled = 1
                WHERE virtual_tour_url LIKE 'http://%' OR virtual_tour_url LIKE 'https://%'
                """
            )
        if "rent_comparisons_json" not in columns:
            conn.execute("ALTER TABLE houses ADD COLUMN rent_comparisons_json TEXT NOT NULL DEFAULT '[]'")
        if "price_review_base_rent" not in columns:
            conn.execute("ALTER TABLE houses ADD COLUMN price_review_base_rent REAL")
        if "price_review_adjustment" not in columns:
            conn.execute("ALTER TABLE houses ADD COLUMN price_review_adjustment REAL")
        if "image_cache_status" not in columns:
            conn.execute("ALTER TABLE houses ADD COLUMN image_cache_status TEXT NOT NULL DEFAULT ''")
        conn.execute(
            """
            UPDATE houses
            SET deposit = rent_price
            WHERE rent_price IS NOT NULL
              AND (deposit IS NULL OR deposit != rent_price)
            """
        )
        app_columns = [item[1] for item in conn.execute("PRAGMA table_info(applications)").fetchall()]
        if "answers_json" not in app_columns:
            conn.execute("ALTER TABLE applications ADD COLUMN answers_json TEXT NOT NULL DEFAULT '{}'")
        if "attachments_json" not in app_columns:
            conn.execute("ALTER TABLE applications ADD COLUMN attachments_json TEXT NOT NULL DEFAULT '[]'")
        if "form_snapshot_json" not in app_columns:
            conn.execute("ALTER TABLE applications ADD COLUMN form_snapshot_json TEXT NOT NULL DEFAULT '{}'")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS application_form_schema (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                schema_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        ensure_schema(conn, utc_now())
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS gemini_api_keys (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                label TEXT,
                api_key TEXT NOT NULL UNIQUE,
                position INTEGER NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 0,
                quota_exhausted_at TEXT,
                last_error TEXT,
                last_used_at TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        seed_gemini_api_keys(conn)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS image_cache (
                url_hash TEXT PRIMARY KEY,
                source_url TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                filename TEXT NOT NULL,
                content_type TEXT NOT NULL,
                byte_size INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_image_cache_content ON image_cache(content_hash)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS image_cache_jobs (
                id TEXT PRIMARY KEY,
                house_id TEXT NOT NULL,
                urls_json TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'pending',
                downloaded INTEGER NOT NULL DEFAULT 0,
                skipped_json TEXT NOT NULL DEFAULT '[]',
                error TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS push_requests (
                id TEXT PRIMARY KEY,
                source_type TEXT NOT NULL DEFAULT 'ai_webhook',
                source_label TEXT NOT NULL DEFAULT '',
                source_url TEXT NOT NULL DEFAULT '',
                raw_text TEXT NOT NULL DEFAULT '',
                parsed_summary_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'pending',
                imported_house_ids_json TEXT NOT NULL DEFAULT '[]',
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                decided_at TEXT NOT NULL DEFAULT ''
            )
            """
        )
        token_row = conn.execute("SELECT value FROM site_settings WHERE key = 'ai_push_token'").fetchone()
        if not token_row or not str(token_row[0] or "").strip():
            token = secrets.token_urlsafe(24)
            conn.execute(
                "INSERT INTO site_settings(key, value) VALUES ('ai_push_token', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (token,),
            )
            conn.execute(
                "INSERT INTO settings(key, value) VALUES ('ai_push_token', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (token,),
            )
        enabled_row = conn.execute("SELECT value FROM site_settings WHERE key = 'ai_push_enabled'").fetchone()
        if not enabled_row:
            conn.execute("INSERT OR IGNORE INTO site_settings(key, value) VALUES ('ai_push_enabled', '1')")
            conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES ('ai_push_enabled', '1')")
        conn.commit()
        conn.close()

    def collect_configured_gemini_keys():
        return parse_env_gemini_keys(
            app.config.get("GEMINI_API_KEY") or os.environ.get("GEMINI_API_KEY") or "",
            app.config.get("GEMINI_API_KEYS") or os.environ.get("GEMINI_API_KEYS") or "",
        )

    def seed_gemini_api_keys(conn):
        existing = {row[0] for row in conn.execute("SELECT api_key FROM gemini_api_keys").fetchall()}
        seeded_row = conn.execute(
            "SELECT value FROM settings WHERE key = ?",
            ("gemini_seeded_env_keys",),
        ).fetchone()
        try:
            seeded = set(json.loads(seeded_row[0])) if seeded_row and seeded_row[0] else set()
        except (TypeError, ValueError, json.JSONDecodeError):
            seeded = set()
        max_pos_row = conn.execute("SELECT COALESCE(MAX(position), -1) FROM gemini_api_keys").fetchone()
        next_pos = int(max_pos_row[0]) + 1
        now = utc_now()
        had_rows = bool(existing)
        inserted = 0
        env_keys = collect_configured_gemini_keys()
        for key in env_keys:
            if key in existing:
                seeded.add(key)
                continue
            if key in seeded:
                continue
            label = "Primary Key" if not had_rows and inserted == 0 else f"Key {next_pos + 1}"
            conn.execute(
                """
                INSERT INTO gemini_api_keys (label, api_key, position, is_active, created_at)
                VALUES (?, ?, ?, 0, ?)
                """,
                (label, key, next_pos, now),
            )
            existing.add(key)
            seeded.add(key)
            next_pos += 1
            inserted += 1
        conn.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            ("gemini_seeded_env_keys", json.dumps(sorted(seeded))),
        )
        active = conn.execute("SELECT id FROM gemini_api_keys WHERE is_active = 1 LIMIT 1").fetchone()
        if not active:
            first = conn.execute(
                "SELECT id FROM gemini_api_keys ORDER BY position ASC, id ASC LIMIT 1"
            ).fetchone()
            if first:
                conn.execute("UPDATE gemini_api_keys SET is_active = 1 WHERE id = ?", (first[0],))

    init_db()
    gemini_key_lock = threading.Lock()

    @app.errorhandler(413)
    def too_large(_exc):
        LOG.warning("request too large path=%s", request.path)
        return json_error("The uploaded file is too large.", 413)

    @app.errorhandler(500)
    def server_error(exc):
        LOG.exception("unhandled server error path=%s error=%s", request.path, exc)
        return json_error("The server hit an unexpected error. Check logs for details.", 500)

    def json_error(message, status=400, **extra):
        payload = {"ok": False, "error": message}
        for key, value in extra.items():
            if value is not None:
                payload[key] = value
        return jsonify(payload), status

    def require_admin(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            header = request.headers.get("Authorization", "")
            token = header[7:].strip() if header.lower().startswith("bearer ") else ""
            if not token or not verify_token(token):
                return json_error("Authentication required.", 401)
            return fn(*args, **kwargs)

        return wrapper

    def sign_token(kind="admin", subject=""):
        exp = int(time.time()) + TOKEN_TTL_SECONDS
        payload = f"{kind}:{subject}:{exp}" if kind != "admin" else str(exp)
        sig = hmac.new(
            app.config["SECRET_KEY"].encode("utf-8"),
            payload.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return f"{payload}.{sig}", exp

    def parse_token(token):
        try:
            payload, sig = token.split(".", 1)
            expected = hmac.new(
                app.config["SECRET_KEY"].encode("utf-8"),
                payload.encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()
            if not hmac.compare_digest(expected, sig):
                return None
            if payload.startswith("renter:"):
                _, renter_id, exp = payload.split(":", 2)
                if int(exp) < int(time.time()):
                    return None
                return {"kind": "renter", "id": renter_id}
            if payload.startswith("user:"):
                _, user_id, exp = payload.split(":", 2)
                if int(exp) < int(time.time()):
                    return None
                return {"kind": "user", "id": user_id}
            if int(payload) >= int(time.time()):
                return {"kind": "admin"}
            return None
        except (ValueError, TypeError):
            return None

    def verify_token(token):
        parsed = parse_token(token)
        return bool(parsed and parsed.get("kind") == "admin")

    def bearer_token():
        header = request.headers.get("Authorization", "")
        return header[7:].strip() if header.lower().startswith("bearer ") else ""

    def token_revoked(token):
        if not token:
            return False
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        row = db().execute("SELECT expires_at FROM revoked_tokens WHERE token_hash = ?", (digest,)).fetchone()
        if not row:
            return False
        if int(row["expires_at"] or 0) < int(time.time()):
            db().execute("DELETE FROM revoked_tokens WHERE token_hash = ?", (digest,))
            db().commit()
            return False
        return True

    def current_renter():
        token = bearer_token()
        if token_revoked(token):
            return None
        parsed = parse_token(token)
        if not parsed or parsed.get("kind") != "renter":
            return None
        return db().execute("SELECT * FROM renters WHERE id = ?", (parsed["id"],)).fetchone()

    def current_user():
        token = bearer_token()
        if token_revoked(token):
            return None
        parsed = parse_token(token)
        if not parsed or parsed.get("kind") != "user":
            return None
        return db().execute("SELECT * FROM users WHERE id = ?", (parsed["id"],)).fetchone()

    def current_saver_id():
        user = current_user()
        if user:
            return "user:" + user["id"]
        renter = current_renter()
        if renter:
            return "renter:" + renter["id"]
        return ""

    def user_public(row):
        if not row:
            return None
        return {"id": row["id"], "email": row["email"], "created_at": row["created_at"]}

    def renter_public(row):
        if not row:
            return None
        return {
            "id": row["id"],
            "full_name": row["full_name"],
            "email": row["email"],
            "phone": row["phone"],
            "move_in_date": row["move_in_date"],
            "email_verified": bool(row["email_verified"]),
            "created_at": row["created_at"],
        }

    def get_settings():
        rows = db().execute("SELECT key, value FROM settings").fetchall()
        data = dict(DEFAULT_SETTINGS)
        data.update({row["key"]: row["value"] for row in rows})
        site_rows = db().execute("SELECT key, value FROM site_settings").fetchall()
        data.update({row["key"]: row["value"] for row in site_rows})
        theme = as_text(data.get("website_theme")).lower()
        data["website_theme"] = theme if theme in WEBSITE_THEMES else "default"
        data["holiday_promo_banner"] = normalize_flag(data.get("holiday_promo_banner", "1"))
        data["ai_push_enabled"] = normalize_flag(data.get("ai_push_enabled", "1"))
        data.update(coerce_auto_price_review_settings(data))
        return data

    def public_settings_payload():
        settings = get_settings()
        return {key: settings.get(key, DEFAULT_SETTINGS.get(key, "")) for key in PUBLIC_SETTING_KEYS}

    def admin_settings_payload():
        settings = get_settings()
        data = {key: settings.get(key, DEFAULT_SETTINGS.get(key, "")) for key in ADMIN_SETTING_KEYS}
        if not data.get("discord_webhook_url"):
            data["discord_webhook_url"] = ""
        data["discord_configured"] = bool(discord_webhook_url())
        return data

    def set_setting(key, value):
        stored = as_text(value)
        db().execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, stored),
        )
        if key in PERSISTED_SITE_SETTING_KEYS:
            db().execute(
                "INSERT INTO site_settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, stored),
            )

    def discord_webhook_url():
        stored = as_text(get_settings().get("discord_webhook_url"))
        if stored:
            return stored
        return as_text(os.environ.get("DISCORD_WEBHOOK_URL"))

    def notify_discord_async(event_key, title, fields, color=0x1D5BD6):
        settings = get_settings()
        if event_key and not setting_enabled(settings.get(event_key, "1")):
            return
        webhook = discord_webhook_url()
        if not webhook:
            return
        embed = {
            "title": _clean_text(title, 120),
            "color": color,
            "fields": [
                {"name": _clean_text(item.get("name"), 80), "value": _clean_text(item.get("value") or "—", 500), "inline": bool(item.get("inline"))}
                for item in (fields or [])
            ],
            "footer": {"text": f"Openporch Homes · {wat_now()}"},
        }
        payload = {"embeds": [embed], "allowed_mentions": {"parse": []}}

        def worker():
            try:
                _discord_post(webhook, payload)
            except Exception:
                pass

        if app.config.get("TESTING"):
            worker()
            return
        threading.Thread(target=worker, daemon=True).start()

    def renter_label(renter):
        if not renter:
            return "Guest visitor"
        name = renter["full_name"] or "Registered renter"
        email = renter["email"] or ""
        return f"{name} ({email})" if email else name

    def house_alert_fields(house):
        if not house:
            return [{"name": "Listing", "value": "Website Contact Section"}]
        rent = house["rent_price"]
        rent_text = f"${int(rent):,}/mo" if rent is not None else "Rent on request"
        return [
            {"name": "House address", "value": house["address"] or house["title"] or "—"},
            {"name": "City / ZIP", "value": " ".join(part for part in [house["city"], house["zip_code"]] if part) or "—", "inline": True},
            {"name": "Monthly rent", "value": rent_text, "inline": True},
            {"name": "Beds / baths", "value": f"{house['beds'] if house['beds'] is not None else '–'} bd · {house['baths'] if house['baths'] is not None else '–'} ba", "inline": True},
        ]

    def client_ip():
        cloudflare = (request.headers.get("CF-Connecting-IP") or "").strip()
        if cloudflare:
            return cloudflare
        forwarded = request.headers.get("X-Forwarded-For", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
        return request.remote_addr or ""

    def is_private_ip(value):
        try:
            parsed = ipaddress.ip_address(value)
        except ValueError:
            return True
        return bool(parsed.is_private or parsed.is_loopback or parsed.is_reserved or parsed.is_link_local or parsed.is_multicast)

    def lookup_ip_location(ip):
        if not ip or is_private_ip(ip):
            return {"ok": False, "ip": ip or "", "reason": "private_or_unknown"}
        url = (
            "http://ip-api.com/json/"
            + ip
            + "?fields=status,message,country,countryCode,region,regionName,city,lat,lon"
        )
        req = Request(url, headers={"User-Agent": BROWSER_UA, "Accept": "application/json"})
        try:
            with urlopen(req, timeout=GEO_TIMEOUT) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, ValueError, OSError, json.JSONDecodeError):
            return {"ok": False, "ip": ip, "reason": "lookup_failed"}
        if payload.get("status") != "success":
            return {"ok": False, "ip": ip, "reason": payload.get("message") or "lookup_failed"}
        return {
            "ok": True,
            "ip": ip,
            "city": payload.get("city") or "",
            "region": payload.get("region") or "",
            "region_name": payload.get("regionName") or "",
            "country": payload.get("countryCode") or "",
            "lat": payload.get("lat"),
            "lon": payload.get("lon"),
        }

    def location_score(house, geo):
        if not geo or not geo.get("ok"):
            return 0
        city = (house.get("city") or "").strip().lower()
        state = (house.get("state") or "").strip().upper()
        visitor_city = (geo.get("city") or "").strip().lower()
        visitor_region = (geo.get("region") or "").strip().upper()
        visitor_country = (geo.get("country") or "").strip().upper()
        score = 0
        if visitor_city and city == visitor_city:
            score += 300
        visitor_area = area_for_house(geo.get("city") or "", "", geo.get("region") or "")
        if visitor_area and house.get("area") == visitor_area:
            score += 200
        if visitor_region and state == visitor_region:
            score += 100
        elif visitor_country in {"US", "USA"} and state in {"CA", "FL"}:
            score += 20
        return score

    def showcase_houses(geo, limit=6):
        rows = db().execute("SELECT * FROM houses WHERE status = 'public'").fetchall()
        houses = [public_house(row) for row in rows]
        houses.sort(
            key=lambda house: (
                location_score(house, geo),
                int(house.get("view_count") or 0),
                house.get("created_at") or "",
            ),
            reverse=True,
        )
        return houses[:limit]

    def issue_verification_code(renter_id, email, full_name):
        code = f"{secrets.randbelow(1_000_000):06d}"
        now = utc_now()
        db().execute(
            """
            UPDATE renters
            SET verification_code = ?, verification_sent_at = ?, verification_attempts = 0
            WHERE id = ?
            """,
            (code, now, renter_id),
        )
        db().commit()
        body = (
            f"Hello {full_name},\n\n"
            f"Your Openporch Homes verification code is {code}.\n"
            "It expires in 30 minutes. If you did not create an account, you can ignore this email.\n"
        )
        sent, error = send_email(email, "Your Openporch Homes verification code", body)
        return sent, error, code

    def parse_iso(value):
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed
        except ValueError:
            return None

    def admin_password_ok(given):
        stored_hash = as_text(get_settings().get("admin_password_hash"))
        if stored_hash:
            return verify_password_hash(given, stored_hash)
        password = app.config["ADMIN_PASSWORD"] or os.environ.get("ADMIN_PASSWORD") or ""
        return passwords_match(given, password)

    def house_row(house_id):
        return db().execute("SELECT * FROM houses WHERE id = ?", (house_id,)).fetchone()

    def all_house_match_rows():
        rows = db().execute(
            "SELECT id, title, address, city, state, zip_code, status FROM houses"
        ).fetchall()
        return [dict(row) for row in rows]

    def duplicate_info_for(address="", city="", zip_code="", state="", exclude_id="", extra_houses=None):
        houses = all_house_match_rows()
        if extra_houses:
            houses.extend(extra_houses)
        matches = find_duplicate_matches(
            {"address": address, "city": city, "zip_code": zip_code, "state": state},
            houses,
            exclude_id=exclude_id,
        )
        return duplicate_fields(matches)

    def admin_house_payload(row):
        house = public_house(row, include_private=True)
        house.update(
            duplicate_info_for(
                house.get("address"),
                house.get("city"),
                house.get("zip_code"),
                house.get("state"),
                exclude_id=house.get("id"),
            )
        )
        return house

    def save_photos(house_id, photos, cache_status=None):
        if cache_status is None:
            db().execute(
                "UPDATE houses SET photos = ?, updated_at = ? WHERE id = ?",
                (json.dumps(photos), utc_now(), house_id),
            )
        else:
            db().execute(
                "UPDATE houses SET photos = ?, image_cache_status = ?, updated_at = ? WHERE id = ?",
                (json.dumps(photos), cache_status, utc_now(), house_id),
            )
        db().commit()

    def photo_filename_in_use(filename, conn=None):
        target = conn or db()
        rows = target.execute("SELECT photos FROM houses").fetchall()
        for row in rows:
            try:
                photos = json.loads(row["photos"] or "[]")
            except (TypeError, json.JSONDecodeError):
                photos = []
            for photo in photos:
                if isinstance(photo, dict) and photo.get("filename") == filename:
                    return True
        return False

    def cleanup_photos(photos, conn=None):
        upload_root = Path(app.config["UPLOAD_DIR"]).resolve()
        target = conn or db()
        for photo in photos or []:
            filename = photo.get("filename") or ""
            if not filename or not SAFE_FILENAME.match(filename):
                continue
            if photo_filename_in_use(filename, target):
                continue
            path = (upload_root / filename).resolve()
            if path.parent == upload_root and path.exists():
                try:
                    path.unlink()
                except OSError:
                    pass
            target.execute("DELETE FROM image_cache WHERE filename = ?", (filename,))
        if conn is None:
            db().commit()

    def write_image_bytes(data, content_type_hint=""):
        mime, ext = verify_image_bytes(data)
        if not mime:
            return None
        optimized, mime, ext = optimize_image_bytes(data, mime)
        if not optimized or not mime:
            return None
        stored = write_cached_bytes(app.config["UPLOAD_DIR"], optimized, mime, ext)
        return {
            "id": uuid.uuid4().hex,
            "filename": stored["filename"],
            "url": stored["url"],
            "content_type": stored["content_type"],
            "content_hash": stored["content_hash"],
            "cover": False,
        }

    def image_download_headers(url):
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        headers = {
            "User-Agent": BROWSER_UA,
            "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        if host == "zillowstatic.com" or host.endswith(".zillowstatic.com") or host == "zillow.com" or host.endswith(".zillow.com"):
            headers["Referer"] = "https://www.zillow.com/"
        elif host == "cdn-redfin.com" or host.endswith(".cdn-redfin.com") or host == "redfin.com" or host.endswith(".redfin.com"):
            headers["Referer"] = "https://www.redfin.com/"
        elif (
            host == "rent.com"
            or host.endswith(".rent.com")
            or host == "rentcafe.com"
            or host.endswith(".rentcafe.com")
            or host == "forrent.com"
            or host.endswith(".forrent.com")
            or host == "rentpath.com"
            or host.endswith(".rentpath.com")
        ):
            headers["Referer"] = "https://www.rent.com/"
        elif host == "amh.com" or host.endswith(".amh.com"):
            headers["Referer"] = "https://www.amh.com/"
        elif parsed.scheme and parsed.netloc:
            headers["Referer"] = f"{parsed.scheme}://{parsed.netloc}/"
        return headers

    image_cache_lock = threading.Lock()

    def cache_lookup(url, conn=None):
        digest = url_hash(url)
        target = conn or db()
        row = target.execute(
            "SELECT filename, content_type, content_hash FROM image_cache WHERE url_hash = ?",
            (digest,),
        ).fetchone()
        if not row:
            return None
        path = Path(app.config["UPLOAD_DIR"]) / row["filename"]
        if not path.exists():
            target.execute("DELETE FROM image_cache WHERE url_hash = ?", (digest,))
            if conn is None:
                db().commit()
            return None
        return {
            "id": uuid.uuid4().hex,
            "filename": row["filename"],
            "url": f"/api/uploads/{row['filename']}",
            "content_type": row["content_type"],
            "content_hash": row["content_hash"],
            "url_hash": digest,
            "source_url": url,
            "cover": False,
        }

    def cache_store(url, photo, conn=None):
        digest = url_hash(url)
        target = conn or db()
        target.execute(
            """
            INSERT INTO image_cache (url_hash, source_url, content_hash, filename, content_type, byte_size, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(url_hash) DO UPDATE SET
                source_url = excluded.source_url,
                content_hash = excluded.content_hash,
                filename = excluded.filename,
                content_type = excluded.content_type,
                byte_size = excluded.byte_size
            """,
            (
                digest,
                url,
                photo.get("content_hash") or "",
                photo.get("filename") or "",
                photo.get("content_type") or "",
                int(photo.get("bytes") or 0),
                utc_now(),
            ),
        )
        if conn is None:
            db().commit()

    def fetch_image_bytes(url):
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"}:
            return None, "", "unsupported url"
        try:
            safe_url = assert_safe_fetch_url(url)
        except ValueError as exc:
            return None, "", str(exc) or "unsafe url"
        req = Request(safe_url, headers=image_download_headers(safe_url))
        last_reason = "download failed"
        for attempt in range(IMAGE_DOWNLOAD_RETRIES):
            try:
                with urlopen(req, timeout=IMAGE_TIMEOUT) as resp:
                    final_url = ""
                    if hasattr(resp, "geturl"):
                        final_url = resp.geturl() or ""
                    if final_url:
                        try:
                            assert_safe_fetch_url(final_url)
                        except ValueError as exc:
                            return None, "", str(exc) or "unsafe redirect"
                    status = int(getattr(resp, "status", 200) or 200)
                    content_type = (resp.headers.get("Content-Type", "") or "").split(";")[0].strip().lower()
                    data = resp.read(MAX_IMAGE_BYTES + 1)
                if status != 200:
                    last_reason = f"HTTP {status}"
                    if status < 500:
                        return None, content_type, last_reason
                    continue
                if len(data) > MAX_IMAGE_BYTES:
                    return None, content_type, "image too large"
                return data, content_type, None
            except HTTPError as exc:
                last_reason = f"HTTP {exc.code}"
                if int(exc.code or 0) < 500:
                    return None, "", last_reason
            except (URLError, TimeoutError, ValueError, OSError) as exc:
                last_reason = str(exc) or "download failed"
            if attempt + 1 < IMAGE_DOWNLOAD_RETRIES:
                time.sleep(0.2)
        return None, "", last_reason

    def persist_downloaded_image(url, data, content_type):
        if not content_type_allows_image(content_type) and not sniff_image(data)[0]:
            LOG.warning("image download failed url=%s reason=unexpected content type %s", url, content_type)
            return None, f"unexpected content type {content_type}"
        mime, _ext = verify_image_bytes(data)
        if not mime:
            LOG.warning(
                "image download failed url=%s reason=not an image content_type=%s",
                url,
                content_type or "missing",
            )
            return None, "not an image"
        with image_cache_lock:
            cached = cache_lookup(url)
            if cached:
                return cached, None
            photo = write_image_bytes(data, content_type)
            if not photo:
                LOG.warning("image download failed url=%s reason=not an image", url)
                return None, "not an image"
            photo["source_url"] = url
            photo["url_hash"] = url_hash(url)
            cache_store(url, photo)
        LOG.info("image download ok url=%s bytes=%s content_type=%s", url, len(data), photo.get("content_type"))
        return photo, None

    def download_image(url):
        cached = cache_lookup(url)
        if cached:
            LOG.info("image cache hit url=%s filename=%s", url, cached.get("filename"))
            return cached, None
        data, content_type, reason = fetch_image_bytes(url)
        if reason:
            LOG.warning("image download failed url=%s reason=%s", url, reason)
            return None, reason
        return persist_downloaded_image(url, data, content_type)

    def attach_downloaded_photos(photo_urls):
        photos = []
        skipped = []
        urls = select_single_source_image_urls(as_url_list(photo_urls), limit=MAX_HOUSE_IMAGES)
        if not urls:
            LOG.info("no image URLs to download")
            return photos, skipped
        pending = []
        cached_by_url = {}
        for url in urls:
            cached = cache_lookup(url)
            if cached:
                cached_by_url[url] = cached
            else:
                pending.append(url)
        fetched = {}
        workers = max(1, min(int(app.config.get("IMAGE_CACHE_WORKERS") or IMAGE_CACHE_WORKERS), max(len(pending), 1)))

        def _fetch(url):
            try:
                data, content_type, reason = fetch_image_bytes(url)
            except Exception as exc:
                LOG.exception("image download unexpected error url=%s", url)
                return url, None, "", str(exc)
            return url, data, content_type, reason

        if pending:
            if workers == 1 or len(pending) == 1:
                fetched_rows = [_fetch(url) for url in pending]
            else:
                fetched_rows = []
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futures = [pool.submit(_fetch, url) for url in pending]
                    for future in as_completed(futures):
                        fetched_rows.append(future.result())
            for url, data, content_type, reason in fetched_rows:
                fetched[url] = (data, content_type, reason)
        seen_urls = set()
        for url in urls:
            if url in seen_urls:
                continue
            seen_urls.add(url)
            if url in cached_by_url:
                photo, reason = dict(cached_by_url[url]), None
                photo["id"] = uuid.uuid4().hex
            else:
                data, content_type, reason = fetched.get(url, (None, "", "download failed"))
                if reason:
                    LOG.warning("image download failed url=%s reason=%s", url, reason)
                    photo = None
                else:
                    photo, reason = persist_downloaded_image(url, data, content_type)
            if photo:
                photos.append(photo)
            else:
                skipped.append({"url": url, "reason": reason})
        photos = normalize_photos(photos)
        LOG.info("image download complete downloaded=%s skipped=%s", len(photos), len(skipped))
        return photos, skipped

    def image_import_summary(photos, skipped, source_urls):
        downloaded = len(photos or [])
        if downloaded:
            return {
                "photos_downloaded": downloaded,
                "photos_skipped": skipped or [],
                "no_images_found": False,
                "image_status": f"Downloaded {downloaded} image" + ("" if downloaded == 1 else "s"),
            }
        reason = "No images found"
        if source_urls:
            reason = "No images found"
        return {
            "photos_downloaded": 0,
            "photos_skipped": skipped or [],
            "no_images_found": True,
            "image_status": reason,
        }

    image_cache_wakeup = threading.Event()
    image_cache_worker_started = {"value": False}

    def image_cache_should_inline(total_urls):
        if app.config.get("IMAGE_CACHE_SYNC"):
            return True
        if app.config.get("IMAGE_CACHE_ASYNC"):
            return False
        if app.config.get("TESTING"):
            return True
        limit = int(app.config.get("IMAGE_CACHE_INLINE_LIMIT") or IMAGE_CACHE_INLINE_LIMIT)
        return int(total_urls or 0) <= limit

    def set_house_cache_status(house_id, status):
        db().execute(
            "UPDATE houses SET image_cache_status = ?, updated_at = ? WHERE id = ?",
            (status, utc_now(), house_id),
        )
        db().commit()

    def cache_house_images(house_id, photo_urls):
        row = house_row(house_id)
        if not row:
            return [], [{"url": "", "reason": "house not found"}]
        urls = select_single_source_image_urls(as_url_list(photo_urls), limit=MAX_HOUSE_IMAGES)
        if not urls:
            save_photos(house_id, json.loads(row["photos"] or "[]"), cache_status="none")
            return [], []
        set_house_cache_status(house_id, "caching")
        try:
            photos, skipped = attach_downloaded_photos(urls)
        except Exception:
            LOG.exception("image cache failed house_id=%s", house_id)
            photos, skipped = [], [{"url": "", "reason": "image download failed"}]
        status = "ready" if photos else "none"
        save_photos(house_id, photos, cache_status=status)
        return photos, skipped

    def enqueue_image_cache_job(house_id, photo_urls):
        urls = select_single_source_image_urls(as_url_list(photo_urls), limit=MAX_HOUSE_IMAGES)
        now = utc_now()
        db().execute(
            """
            INSERT INTO image_cache_jobs (
                id, house_id, urls_json, status, downloaded, skipped_json, error, created_at, updated_at
            ) VALUES (?, ?, ?, 'pending', 0, '[]', '', ?, ?)
            """,
            (uuid.uuid4().hex, house_id, json.dumps(urls), now, now),
        )
        db().commit()
        set_house_cache_status(house_id, "caching" if urls else "none")
        image_cache_wakeup.set()

    def claim_image_cache_job():
        row = db().execute(
            "SELECT * FROM image_cache_jobs WHERE status = 'pending' ORDER BY created_at ASC LIMIT 1"
        ).fetchone()
        if not row:
            return None
        updated = db().execute(
            "UPDATE image_cache_jobs SET status = 'running', updated_at = ? WHERE id = ? AND status = 'pending'",
            (utc_now(), row["id"]),
        )
        db().commit()
        if updated.rowcount != 1:
            return None
        return row

    def finish_image_cache_job(job_id, photos, skipped, error=""):
        db().execute(
            """
            UPDATE image_cache_jobs
            SET status = ?, downloaded = ?, skipped_json = ?, error = ?, updated_at = ?
            WHERE id = ?
            """,
            ("failed" if error else "done", len(photos or []), json.dumps(skipped or []), error, utc_now(), job_id),
        )
        db().commit()

    def process_image_cache_jobs(limit=0):
        processed = 0
        while True:
            if limit and processed >= limit:
                break
            job = claim_image_cache_job()
            if not job:
                break
            try:
                urls = json.loads(job["urls_json"] or "[]")
            except json.JSONDecodeError:
                urls = []
            try:
                photos, skipped = cache_house_images(job["house_id"], urls)
                finish_image_cache_job(job["id"], photos, skipped)
            except Exception as exc:
                LOG.exception("image cache job failed job_id=%s house_id=%s", job["id"], job["house_id"])
                finish_image_cache_job(job["id"], [], [], str(exc))
                set_house_cache_status(job["house_id"], "none")
            processed += 1
        return processed

    def image_cache_worker_loop():
        while True:
            try:
                with app.app_context():
                    process_image_cache_jobs()
            except Exception:
                LOG.exception("image cache worker loop error")
            image_cache_wakeup.wait(timeout=2)
            image_cache_wakeup.clear()

    def start_image_cache_worker():
        if image_cache_worker_started["value"]:
            return
        if app.config.get("TESTING") and not app.config.get("IMAGE_CACHE_ASYNC"):
            return
        image_cache_worker_started["value"] = True
        try:
            db().execute(
                "UPDATE image_cache_jobs SET status = 'pending', updated_at = ? WHERE status = 'running'",
                (utc_now(),),
            )
            db().commit()
        except sqlite3.Error:
            LOG.exception("could not resume interrupted image cache jobs")
        thread = threading.Thread(target=image_cache_worker_loop, name="openporch-image-cache", daemon=True)
        thread.start()

    def schedule_house_image_cache(house_jobs):
        total_urls = sum(len(item.get("photo_urls") or []) for item in house_jobs)
        inline = image_cache_should_inline(total_urls)
        results = {}
        if inline:
            for item in house_jobs:
                photos, skipped = cache_house_images(item["house_id"], item.get("photo_urls") or [])
                results[item["house_id"]] = (photos, skipped, False)
            return results
        for item in house_jobs:
            enqueue_image_cache_job(item["house_id"], item.get("photo_urls") or [])
            results[item["house_id"]] = ([], [], True)
        start_image_cache_worker()
        return results

    def redact_gemini_secrets(text):
        cleaned = redact_secrets(text)
        try:
            rows = db().execute("SELECT api_key FROM gemini_api_keys").fetchall()
        except sqlite3.Error:
            rows = []
        extras = collect_configured_gemini_keys()
        secrets_found = [row["api_key"] for row in rows] + extras
        for secret in secrets_found:
            if secret and secret in cleaned:
                cleaned = cleaned.replace(secret, mask_api_key(secret))
        return cleaned

    def gemini_key_public(row):
        return {
            "id": row["id"],
            "label": row["label"] or "",
            "masked_key": mask_api_key(row["api_key"]),
            "position": row["position"],
            "is_active": bool(row["is_active"]),
            "quota_exhausted_at": row["quota_exhausted_at"],
            "last_error": row["last_error"],
            "last_used_at": row["last_used_at"],
            "created_at": row["created_at"],
        }

    def list_gemini_key_rows():
        seed_gemini_api_keys(db())
        db().commit()
        return db().execute(
            "SELECT * FROM gemini_api_keys ORDER BY position ASC, id ASC"
        ).fetchall()

    def list_gemini_keys_public():
        return [gemini_key_public(row) for row in list_gemini_key_rows()]

    def gemini_keys_configured():
        if list_gemini_key_rows():
            return True
        return bool(collect_configured_gemini_keys())

    def get_active_gemini_key_row():
        rows = list_gemini_key_rows()
        if not rows:
            return None
        for row in rows:
            if row["is_active"]:
                return row
        first = rows[0]
        db().execute("UPDATE gemini_api_keys SET is_active = 0")
        db().execute("UPDATE gemini_api_keys SET is_active = 1 WHERE id = ?", (first["id"],))
        db().commit()
        return db().execute("SELECT * FROM gemini_api_keys WHERE id = ?", (first["id"],)).fetchone()

    def set_active_gemini_key(key_id, clear_quota=False):
        row = db().execute("SELECT * FROM gemini_api_keys WHERE id = ?", (key_id,)).fetchone()
        if not row:
            return None
        db().execute("UPDATE gemini_api_keys SET is_active = 0")
        if clear_quota:
            db().execute(
                "UPDATE gemini_api_keys SET is_active = 1, quota_exhausted_at = NULL, last_error = NULL WHERE id = ?",
                (key_id,),
            )
        else:
            db().execute("UPDATE gemini_api_keys SET is_active = 1 WHERE id = ?", (key_id,))
        db().commit()
        return db().execute("SELECT * FROM gemini_api_keys WHERE id = ?", (key_id,)).fetchone()

    def mark_gemini_key_used(key_id):
        db().execute(
            "UPDATE gemini_api_keys SET last_used_at = ? WHERE id = ?",
            (utc_now(), key_id),
        )
        db().commit()

    def mark_gemini_key_quota(key_id, error_summary):
        db().execute(
            """
            UPDATE gemini_api_keys
            SET quota_exhausted_at = ?, last_error = ?
            WHERE id = ?
            """,
            (utc_now(), redact_gemini_secrets(error_summary)[:240], key_id),
        )
        db().commit()

    def next_gemini_key_after(current_id, tried_ids):
        rows = list_gemini_key_rows()
        if not rows:
            return None
        ids = [row["id"] for row in rows]
        try:
            start = ids.index(current_id)
        except ValueError:
            start = -1
        for offset in range(1, len(rows) + 1):
            candidate = rows[(start + offset) % len(rows)]
            if candidate["id"] not in tried_ids:
                return candidate
        return None

    def compact_gemini_key_positions():
        rows = db().execute(
            "SELECT id FROM gemini_api_keys ORDER BY position ASC, id ASC"
        ).fetchall()
        for index, row in enumerate(rows):
            db().execute("UPDATE gemini_api_keys SET position = ? WHERE id = ?", (index, row["id"]))
        db().commit()

    def gemini_day():
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def gemini_calls_today():
        row = db().execute(
            "SELECT calls FROM gemini_usage WHERE day = ?", (gemini_day(),)
        ).fetchone()
        return int(row["calls"]) if row else 0

    def bump_gemini_usage():
        day = gemini_day()
        db().execute(
            """
            INSERT INTO gemini_usage(day, calls) VALUES (?, 1)
            ON CONFLICT(day) DO UPDATE SET calls = calls + 1
            """,
            (day,),
        )
        db().commit()

    def pace():
        if app.config.get("TESTING"):
            return
        delay = float(app.config.get("GEMINI_PACE_SECONDS") or 0)
        last = getattr(app, "_last_gemini_at", 0)
        wait = delay - (time.time() - last)
        if wait > 0:
            time.sleep(wait)
        app._last_gemini_at = time.time()

    def extract_gemini_text(payload):
        feedback = payload.get("promptFeedback") or payload.get("prompt_feedback") or {}
        block_reason = feedback.get("blockReason") or feedback.get("block_reason")
        if block_reason:
            raise ValueError(f"Gemini blocked the lookup ({block_reason}).")
        candidates = payload.get("candidates") or []
        if not candidates:
            raise ValueError(payload.get("error", {}).get("message") or "Gemini returned no candidates")
        candidate = candidates[0] or {}
        finish = candidate.get("finishReason") or candidate.get("finish_reason") or ""
        parts = ((candidate.get("content") or {}).get("parts")) or []
        texts = []
        thought_parts = 0
        for part in parts:
            if part.get("thought"):
                thought_parts += 1
                continue
            if part.get("text"):
                texts.append(part.get("text"))
        text = "\n".join(texts).strip()
        LOG.info(
            "gemini candidate finish=%s parts=%s thought_parts=%s text_chars=%s",
            finish or "unknown",
            len(parts),
            thought_parts,
            len(text),
        )
        if not text:
            if str(finish).upper() == "MAX_TOKENS":
                raise ValueError(
                    "Gemini truncated the house-info response (MAX_TOKENS). "
                    "Increase GEMINI_MAX_OUTPUT_TOKENS and retry."
                )
            raise ValueError(f"Gemini returned an empty response (finishReason={finish or 'unknown'}).")
        if str(finish).upper() == "MAX_TOKENS":
            LOG.warning("gemini response finished with MAX_TOKENS; attempting to parse truncated text")
        return text

    def gemini_request(model, prompt, use_search, api_key=None):
        api_key = (api_key or "").strip()
        if not api_key:
            active = get_active_gemini_key_row()
            api_key = (active["api_key"] if active else "") or ""
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured.")
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent"
        )
        timeout = int(app.config.get("GEMINI_TIMEOUT_SECONDS") or GEMINI_TIMEOUT_SECONDS)
        max_tokens = int(app.config.get("GEMINI_MAX_OUTPUT_TOKENS") or GEMINI_MAX_OUTPUT_TOKENS)
        body = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.2, "maxOutputTokens": max_tokens},
        }
        if use_search:
            body["tools"] = [{"google_search": {}}]
        data = json.dumps(body).encode("utf-8")
        req = Request(
            url,
            data=data,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": api_key,
            },
        )
        LOG.info("gemini request model=%s search=%s timeout=%s max_tokens=%s", model, use_search, timeout, max_tokens)
        try:
            with urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
                status = getattr(resp, "status", 200)
                LOG.info("gemini response model=%s status=%s bytes=%s", model, status, len(raw))
                return json.loads(raw), None
        except HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            LOG.warning(
                "gemini HTTP error model=%s status=%s body=%s",
                model,
                exc.code,
                redact_gemini_secrets(summarize_upstream_error(err_body)),
            )
            return None, {"status": exc.code, "body": err_body}
        except (URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            LOG.warning("gemini transport error model=%s error=%s", model, redact_gemini_secrets(exc))
            return None, {"status": 0, "body": str(exc)}

    def gemini_lookup_with_key(prompt, api_key):
        primary = app.config["GEMINI_MODEL"]
        fallback = app.config["GEMINI_FALLBACK_MODEL"]
        models = [primary, fallback, primary, fallback]
        last_error = "Gemini lookup failed."
        last_status = None
        for attempt in range(4):
            pace()
            model = models[attempt]
            bump_gemini_usage()
            payload, error = gemini_request(model, prompt, use_search=True, api_key=api_key)
            if error and is_gemini_quota_error(error.get("status"), error.get("body")):
                return None, {
                    "quota": True,
                    "status": error.get("status"),
                    "error": redact_gemini_secrets(summarize_upstream_error(error.get("body") or last_error)),
                }
            if error and error.get("status") == 400:
                LOG.info("gemini search grounding rejected for model=%s; retrying without tools", model)
                payload, error = gemini_request(model, prompt, use_search=False, api_key=api_key)
                if error and is_gemini_quota_error(error.get("status"), error.get("body")):
                    return None, {
                        "quota": True,
                        "status": error.get("status"),
                        "error": redact_gemini_secrets(summarize_upstream_error(error.get("body") or last_error)),
                    }
            if payload:
                try:
                    return extract_gemini_text(payload), None
                except (ValueError, json.JSONDecodeError, KeyError) as exc:
                    last_error = str(exc)
                    LOG.warning("gemini parse/extract failed model=%s attempt=%s error=%s", model, attempt + 1, last_error)
            else:
                last_status = (error or {}).get("status")
                last_error = redact_gemini_secrets(
                    summarize_upstream_error((error or {}).get("body") or last_error)
                )
                LOG.warning(
                    "gemini lookup attempt failed model=%s attempt=%s status=%s error=%s",
                    model,
                    attempt + 1,
                    last_status,
                    last_error,
                )
            if attempt < 3 and not app.config.get("TESTING"):
                time.sleep(GEMINI_BACKOFF[attempt])
        if last_status in {401, 403}:
            return None, {
                "quota": False,
                "status": last_status,
                "error": "Gemini rejected the API key. Check GEMINI_API_KEY on the server and retry.",
            }
        return None, {"quota": False, "status": last_status, "error": last_error}

    def gemini_lookup_text(prompt):
        if gemini_calls_today() >= int(app.config["GEMINI_DAILY_CAP"]):
            raise RuntimeError("Daily Gemini lookup cap reached. Try again tomorrow.")
        tried_ids = set()
        quota_failures = 0
        configured = list_gemini_key_rows()
        if not configured:
            raise RuntimeError("GEMINI_API_KEY is not configured.")
        while True:
            with gemini_key_lock:
                active = get_active_gemini_key_row()
                if not active:
                    raise RuntimeError("GEMINI_API_KEY is not configured.")
                if active["id"] in tried_ids:
                    nxt = next_gemini_key_after(active["id"], tried_ids)
                    if not nxt:
                        break
                    active = set_active_gemini_key(nxt["id"], clear_quota=False)
                key_id = active["id"]
                api_key = active["api_key"]
            text, failure = gemini_lookup_with_key(prompt, api_key)
            if text:
                mark_gemini_key_used(key_id)
                return text
            tried_ids.add(key_id)
            if failure and failure.get("quota"):
                quota_failures += 1
                mark_gemini_key_quota(key_id, failure.get("error") or "Gemini quota exhausted.")
                LOG.warning("gemini quota exhausted key_id=%s; advancing sticky fallback", key_id)
                with gemini_key_lock:
                    nxt = next_gemini_key_after(key_id, tried_ids)
                    if not nxt:
                        break
                    set_active_gemini_key(nxt["id"], clear_quota=False)
                continue
            raise RuntimeError((failure or {}).get("error") or "Gemini lookup failed.")
        if quota_failures and quota_failures >= len(tried_ids) and len(tried_ids) >= len(configured):
            raise RuntimeError("All configured Gemini API keys reached their quota limit.")
        raise RuntimeError("All configured Gemini API keys reached their quota limit.")

    def lookup_prompt(address):
        return house_info_prompt([address], resolve_house_state("", address))

    def house_info_prompt(addresses, state=""):
        return build_house_info_prompt(addresses, state)

    def parse_lookup_output(text, address):
        if looks_like_rental_report(text):
            parsed = parse_rental_report(text, fallback_addresses=[address])
            house = parsed["houses"][0]
            LOG.info(
                "lookup parsed rental report address=%s warnings=%s",
                house.get("address"),
                len(parsed["diagnostics"].get("warnings") or []),
            )
            return house, parsed["diagnostics"]
        raw = parse_json_payload(text)
        if isinstance(raw, list):
            raw = next((item for item in raw if isinstance(item, dict)), {})
        if not isinstance(raw, dict):
            raise ValueError("Gemini returned data that was neither a Florida or California rental report nor house JSON.")
        LOG.info("lookup parsed legacy JSON house info for address=%s", address)
        return normalize_lookup(raw, address), {"warnings": [], "errors": [], "format": "json"}

    def normalize_lookup(data, fallback_address):
        amenities = sanitize_renter_facing_list(as_amenities(data.get("amenities")))
        photo_urls = select_single_source_image_urls(as_url_list(data.get("photo_urls")))
        address = as_text(data.get("address")) or fallback_address
        zip_code = as_text(data.get("zip_code") or data.get("zip"))
        state = resolve_house_state(
            as_text(data.get("state")),
            address,
            fallback_address,
            as_text(data.get("city")),
            zip_code=zip_code,
        )
        comparisons = rent_comparisons_from_fields(data)
        reported_rent = as_number(data.get("rent_price") or data.get("rent") or data.get("MONTHLY_RENT_USD"))
        tour_urls = extract_tour_urls_from_mapping(data)
        virtual_tour = clean_virtual_tour_url(tour_urls[0] if tour_urls else data.get("virtual_tour_url"))
        listing_url = as_text(
            data.get("zillow_url")
            or data.get("listing_url")
            or data.get("PRIMARY_LISTING_URL")
            or data.get("primary_listing_url")
        )
        return {
            "title": sanitize_renter_facing_text(as_text(data.get("title"))) or address or fallback_address,
            "address": address,
            "city": as_text(data.get("city")),
            "state": state,
            "zip_code": zip_code,
            "neighborhood": sanitize_renter_facing_text(as_text(data.get("neighborhood"))),
            "rent_price": reported_rent,
            "deposit": as_number(data.get("deposit")),
            "beds": as_number(data.get("beds")),
            "baths": as_number(data.get("baths")),
            "sqft": as_number(data.get("sqft")),
            "property_type": as_text(data.get("property_type")),
            "year_built": as_number(data.get("year_built")),
            "available_date": as_text(data.get("available_date")),
            "pet_policy": sanitize_renter_facing_text(as_text(data.get("pet_policy"))),
            "parking": sanitize_renter_facing_text(as_text(data.get("parking"))),
            "lease_term": sanitize_renter_facing_text(as_text(data.get("lease_term"))),
            "description": sanitize_renter_facing_text(as_text(data.get("description"))),
            "amenities": amenities,
            "zillow_url": listing_url,
            "virtual_tour_url": virtual_tour,
            "virtual_tour_enabled": tour_flag_enabled(
                data.get("virtual_tour_enabled"),
                virtual_tour,
            ),
            "photo_urls": photo_urls,
            "ai_notes": as_text(data.get("ai_notes")),
            "rent_comparisons": comparisons,
        }

    def insert_house(fields, status="pending"):
        house_id = as_text(fields.get("id")) or uuid.uuid4().hex
        now = utc_now()
        photos = fields.get("photos") or []
        fields = dict(fields)
        for field in ("title", "neighborhood", "pet_policy", "parking", "lease_term", "description"):
            if field in fields:
                fields[field] = sanitize_renter_facing_text(as_text(fields.get(field)))
        if not fields.get("title"):
            fields["title"] = fields.get("address") or ""
        fields["amenities"] = sanitize_renter_facing_list(fields.get("amenities") or [])
        fields["rent_comparisons"] = parse_rent_comparisons(fields.get("rent_comparisons"))
        reviewed = apply_auto_price_review(fields.get("rent_price"), get_settings())
        rent_price = reviewed["rent_price"] if reviewed else fields.get("rent_price")
        price_review_base_rent = reviewed["price_review_base_rent"] if reviewed else None
        price_review_adjustment = reviewed["price_review_adjustment"] if reviewed else None
        deposit = rent_price if rent_price not in (None, "") else fields.get("deposit")
        db().execute(
            """
            INSERT INTO houses (
                id, title, address, city, state, zip_code, neighborhood, rent_price, deposit,
                beds, baths, sqft, property_type, year_built, available_date, pet_policy, parking,
                lease_term, description, amenities, zillow_url, virtual_tour_url, virtual_tour_enabled, photos, photo_urls,
                ai_notes, rent_comparisons_json, status, created_at, updated_at,
                price_review_base_rent, price_review_adjustment, image_cache_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                house_id,
                fields.get("title") or "",
                fields.get("address") or "",
                fields.get("city") or "",
                resolve_house_state(
                    fields.get("state"),
                    fields.get("address"),
                    fields.get("city"),
                    zip_code=fields.get("zip_code"),
                ),
                fields.get("zip_code") or "",
                fields.get("neighborhood") or "",
                rent_price,
                deposit,
                fields.get("beds"),
                fields.get("baths"),
                fields.get("sqft"),
                fields.get("property_type") or "",
                fields.get("year_built"),
                fields.get("available_date") or "",
                fields.get("pet_policy") or "",
                fields.get("parking") or "",
                default_lease_term(fields.get("lease_term")),
                fields.get("description") or "",
                json.dumps(fields.get("amenities") or []),
                fields.get("zillow_url") or "",
                clean_virtual_tour_url(fields.get("virtual_tour_url")),
                tour_flag_enabled(
                    fields.get("virtual_tour_enabled"),
                    clean_virtual_tour_url(fields.get("virtual_tour_url")),
                ),
                json.dumps(photos),
                json.dumps(fields.get("photo_urls") or []),
                fields.get("ai_notes") or "",
                json.dumps(parse_rent_comparisons(fields.get("rent_comparisons"))),
                status,
                now,
                now,
                price_review_base_rent,
                price_review_adjustment,
                as_text(fields.get("image_cache_status")),
            ),
        )
        db().commit()
        return house_row(house_id)

    def apply_house_updates(row, payload):
        updates = {}
        for field in HOUSE_FIELDS:
            if field not in payload:
                continue
            value = payload[field]
            if field == "amenities":
                updates[field] = json.dumps(sanitize_renter_facing_list(as_amenities(value)))
            elif field in NUMERIC_FIELDS:
                updates[field] = as_number(value)
            elif field == "status":
                status = as_text(value)
                if status not in HOUSE_STATUSES:
                    raise ValueError("Invalid house status.")
                updates[field] = status
            elif field == "virtual_tour_url":
                updates[field] = clean_virtual_tour_url(value)
            elif field in {"title", "neighborhood", "pet_policy", "parking", "lease_term", "description"}:
                updates[field] = sanitize_renter_facing_text(as_text(value))
            elif field == "state":
                explicit = normalize_state_code(as_text(value))
                updates[field] = explicit if explicit in {"CA", "FL"} else resolve_house_state(
                    as_text(value),
                    payload.get("address") or row["address"],
                    payload.get("city") or row["city"],
                    zip_code=payload.get("zip_code") or row["zip_code"],
                )
            else:
                updates[field] = as_text(value)
        next_url = updates["virtual_tour_url"] if "virtual_tour_url" in updates else clean_virtual_tour_url(row["virtual_tour_url"])
        if "virtual_tour_enabled" in payload or "virtual_tour_url" in payload:
            requested = payload["virtual_tour_enabled"] if "virtual_tour_enabled" in payload else None
            if not next_url:
                updates["virtual_tour_enabled"] = 0
            elif requested is None:
                updates["virtual_tour_enabled"] = 1
            else:
                updates["virtual_tour_enabled"] = tour_flag_enabled(requested, next_url)
        if "photos" in payload and isinstance(payload["photos"], list):
            updates["photos"] = json.dumps(payload["photos"])
        if "rent_comparisons" in payload or "OTHER_SITE_RENT_PRICES" in payload or "COMPETITOR_RENT_PRICES" in payload:
            updates["rent_comparisons_json"] = json.dumps(rent_comparisons_from_fields(payload))
        if "rent_price" in updates and updates["rent_price"] not in (None, ""):
            updates["deposit"] = updates["rent_price"]
        if not updates:
            return row
        updates["updated_at"] = utc_now()
        assignments = ", ".join(f"{key} = ?" for key in updates)
        values = list(updates.values()) + [row["id"]]
        db().execute(f"UPDATE houses SET {assignments} WHERE id = ?", values)
        db().commit()
        return house_row(row["id"])

    def lookup_and_create(address):
        address = as_text(address)
        if not address:
            raise ValueError("Address is required.")
        LOG.info("lookup start address=%s", address)
        text = gemini_lookup_text(lookup_prompt(address))
        fields, diagnostics = parse_lookup_output(text, address)
        source_urls = select_single_source_image_urls(fields.get("photo_urls") or [])
        fields["photo_urls"] = source_urls
        fields["photos"] = []
        prior = duplicate_info_for(
            fields.get("address") or address,
            fields.get("city"),
            fields.get("zip_code"),
            fields.get("state"),
        )
        if not prior["is_duplicate"]:
            prior = duplicate_info_for(address)
        row = insert_house(fields, status="pending")
        cache_results = schedule_house_image_cache([{"house_id": row["id"], "photo_urls": source_urls}])
        photos, skipped, caching = cache_results.get(row["id"], ([], [], False))
        row = house_row(row["id"])
        house = admin_house_payload(row)
        image_info = image_import_summary(photos, skipped, source_urls)
        if caching:
            image_info["image_status"] = "Caching photos in the background"
            image_info["no_images_found"] = False
            image_info["image_cache_status"] = "caching"
        LOG.info(
            "lookup created house_id=%s address=%s photos=%s skipped=%s no_images=%s duplicate=%s",
            house["id"],
            house.get("address"),
            len(photos),
            len(skipped),
            image_info["no_images_found"],
            prior["is_duplicate"],
        )
        return {
            "ok": True,
            "house": house,
            **prior,
            "warnings": diagnostics.get("warnings") or [],
            **image_info,
        }

    def filter_public_houses(rows):
        q = as_text(request.args.get("q")).lower()
        min_rent = as_number(request.args.get("min_rent"))
        max_rent = as_number(request.args.get("max_rent"))
        beds = as_number(request.args.get("beds"))
        baths = as_number(request.args.get("baths"))
        property_type = as_text(request.args.get("property_type")).lower()
        pet = as_text(request.args.get("pet_friendly")).lower()
        tour = as_text(request.args.get("has_virtual_tour")).lower()
        area = as_text(request.args.get("area")).lower()
        state_filter = as_text(request.args.get("state")).upper()
        if state_filter in {"FLORIDA"}:
            state_filter = "FL"
        elif state_filter in {"CALIFORNIA"}:
            state_filter = "CA"
        sort = as_text(request.args.get("sort")) or "newest"
        houses = [public_house(row) for row in rows]
        filtered = []
        for house in houses:
            hay = " ".join(
                [
                    house.get("title") or "",
                    house.get("address") or "",
                    house.get("city") or "",
                    house.get("neighborhood") or "",
                    house.get("zip_code") or "",
                    house.get("state") or "",
                    "Florida" if (house.get("state") or "").upper() == "FL" else "",
                    "California" if (house.get("state") or "").upper() == "CA" else "",
                ]
            ).lower()
            if q and q not in hay:
                continue
            rent = house.get("rent_price")
            if min_rent is not None and (rent is None or rent < min_rent):
                continue
            if max_rent is not None and (rent is None or rent > max_rent):
                continue
            if beds is not None and (house.get("beds") is None or house["beds"] < beds):
                continue
            if baths is not None and (house.get("baths") is None or house["baths"] < baths):
                continue
            if property_type and (house.get("property_type") or "").lower() != property_type:
                continue
            if pet in {"1", "true", "yes"} and not house.get("pet_friendly"):
                continue
            if tour in {"1", "true", "yes"} and not house.get("has_virtual_tour"):
                continue
            if area and (house.get("area") or "") != area:
                continue
            if state_filter in {"CA", "FL"} and (house.get("state") or "").upper() != state_filter:
                continue
            filtered.append(house)
        if sort == "rent_asc":
            filtered.sort(key=lambda item: (item.get("rent_price") is None, item.get("rent_price") or 0))
        elif sort == "rent_desc":
            filtered.sort(key=lambda item: (item.get("rent_price") is None, -(item.get("rent_price") or 0)))
        elif sort == "beds":
            filtered.sort(key=lambda item: (item.get("beds") is None, -(item.get("beds") or 0)))
        else:
            filtered.sort(key=lambda item: item.get("created_at") or "", reverse=True)
        return filtered

    def application_dict(row):
        house = house_row(row["house_id"]) if row["house_id"] else None
        return application_payload(row, house)

    def current_application_schema():
        return ensure_schema(db(), utc_now())

    def public_house_lookup(house_id):
        house = house_row(house_id) if house_id else None
        if not house or house["status"] != "public":
            return None
        return house

    def thread_dict(row, include_messages=False):
        house = house_row(row["house_id"]) if row["house_id"] else None
        last = db().execute(
            "SELECT body, sender, created_at FROM chat_messages WHERE thread_id = ? ORDER BY created_at DESC LIMIT 1",
            (row["id"],),
        ).fetchone()
        data = {
            "id": row["id"],
            "token": row["token"],
            "name": row["name"],
            "email": row["email"],
            "house_id": row["house_id"],
            "house_title": house["title"] if house else "",
            "house_address": house["address"] if house else "",
            "status": row["status"],
            "unread_admin": row["unread_admin"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "last_message": last["body"] if last else "",
            "last_sender": last["sender"] if last else "",
        }
        if include_messages:
            messages = db().execute(
                "SELECT id, sender, body, created_at FROM chat_messages WHERE thread_id = ? ORDER BY created_at ASC",
                (row["id"],),
            ).fetchall()
            data["messages"] = [dict(item) for item in messages]
        return data

    @app.get("/api/health")
    def health():
        return jsonify({"ok": True, "service": "openporch-homes"})

    @app.get("/api/settings")
    def public_settings():
        return jsonify({"ok": True, "settings": public_settings_payload()})

    @app.get("/api/site-settings")
    def public_site_settings():
        settings = get_settings()
        return jsonify(
            {
                "ok": True,
                "settings": {key: settings.get(key, DEFAULT_SETTINGS.get(key, "")) for key in SITE_SETTING_KEYS},
            }
        )

    @app.get("/api/areas")
    def list_areas():
        rows = db().execute(
            "SELECT * FROM houses WHERE status = 'public'"
        ).fetchall()
        houses = [public_house(row) for row in rows]
        catalog = load_site_design()
        areas = []
        for area in catalog.get("areas") or []:
            matched = [house for house in houses if house.get("area") == area.get("id")]
            rents = [house["rent_price"] for house in matched if house.get("rent_price") is not None]
            rents.sort()
            median = rents[len(rents) // 2] if rents else None
            areas.append(
                {
                    "id": area.get("id"),
                    "name": area.get("name"),
                    "blurb": area.get("blurb") or "",
                    "image": area.get("image") or "",
                    "cities": area.get("cities") or [],
                    "state": area.get("state") or "",
                    "count": len(matched),
                    "median_rent": median,
                }
            )
        return jsonify({"ok": True, "areas": areas})

    @app.get("/api/geo")
    def visitor_geo():
        location = lookup_ip_location(client_ip())
        return jsonify({"ok": True, "location": location})

    @app.get("/api/houses/showcase")
    def public_showcase():
        location = lookup_ip_location(client_ip())
        houses = list_houses_payload(showcase_houses(location, limit=6))
        mode = get_settings().get("homepage_showcase_mode") or "standard"
        return jsonify(
            {
                "ok": True,
                "mode": mode,
                "location": location,
                "houses": houses,
                "count": len(houses),
                "rotate_seconds": 10,
            }
        )

    @app.get("/api/houses")
    def list_public_houses():
        rows = db().execute(
            "SELECT * FROM houses WHERE status = 'public' ORDER BY created_at DESC"
        ).fetchall()
        houses = list_houses_payload(filter_public_houses(rows))
        return jsonify({"ok": True, "houses": houses, "count": len(houses)})

    @app.get("/api/houses/<house_id>")
    def public_house_detail(house_id):
        row = house_row(house_id)
        if not row or row["status"] != "public":
            return json_error("Listing not found.", 404)
        return jsonify({"ok": True, "house": public_house(row)})

    def brand_icon_path(filename):
        for directory in (BASE_DIR, BASE_DIR.parent):
            path = directory / filename
            if path.is_file():
                return directory, path
        return None, None

    def send_brand_icon(filename, mimetype):
        directory, path = brand_icon_path(filename)
        if not path:
            return json_error("Icon not found.", 404)
        return send_from_directory(directory, filename, mimetype=mimetype)

    @app.get("/logo.svg")
    @app.get("/favicon.svg")
    def brand_logo_svg():
        return send_brand_icon("logo.svg", "image/svg+xml")

    @app.get("/favicon-32.png")
    def brand_favicon_png():
        return send_brand_icon("favicon-32.png", "image/png")

    @app.get("/favicon.ico")
    def brand_favicon_ico():
        directory, path = brand_icon_path("favicon.ico")
        if path:
            return send_from_directory(directory, "favicon.ico", mimetype="image/x-icon")
        return send_brand_icon("favicon-32.png", "image/png")

    @app.get("/apple-touch-icon.png")
    @app.get("/apple-touch-icon-precomposed.png")
    def brand_apple_touch_icon():
        return send_brand_icon("apple-touch-icon.png", "image/png")

    @app.get("/favicon-192.png")
    def brand_favicon_192():
        return send_brand_icon("favicon-192.png", "image/png")

    @app.get("/api/uploads/thumbs/<filename>")
    @app.get("/uploads/thumbs/<filename>")
    def uploaded_thumb_file(filename):
        if not SAFE_FILENAME.match(filename):
            return json_error("Invalid filename.", 400)
        directory = Path(app.config["UPLOAD_DIR"]) / thumb_dirname()
        path = directory / filename
        if not path.is_file():
            return json_error("File not found.", 404)
        return send_cached_upload(path, guess_upload_mime(filename), "thumb-" + filename)

    @app.get("/api/uploads/<filename>")
    @app.get("/uploads/<filename>")
    def uploaded_file(filename):
        if not SAFE_FILENAME.match(filename):
            return json_error("Invalid filename.", 400)
        directory = Path(app.config["UPLOAD_DIR"])
        path = directory / filename
        if not path.exists():
            return json_error("File not found.", 404)
        width = parse_thumb_width(request.args.get("w") or request.args.get("width"))
        if width:
            thumb_path, thumb_mime = ensure_thumbnail(directory, filename, width)
            if thumb_path and thumb_path != path:
                mime = thumb_mime or guess_upload_mime(thumb_path.name)
                return send_cached_upload(thumb_path, mime, f"{filename}-w{width}-{thumb_path.suffix}")
        return send_cached_upload(path, guess_upload_mime(filename), filename)

    @app.get("/api/application-form")
    def public_application_form():
        schema = current_application_schema()
        db().commit()
        return jsonify({"ok": True, "schema": schema})

    @app.post("/api/applications")
    def create_application():
        schema = current_application_schema()
        payload, answers_in, files = parse_submission(request)
        answers, pending_files, error = validate_answers(
            schema,
            answers_in,
            files,
            public_house_lookup,
        )
        if error:
            return json_error(error)
        full_name, email, phone = extract_identity(schema, answers, payload)
        mapped = legacy_columns(schema, answers)
        house_id = as_text(payload.get("house_id") or answers.get("house_id") or mapped.get("house_id"))
        if house_id and not public_house_lookup(house_id):
            return json_error("Select an available listing.")
        if email and not EMAIL_RE.match(email):
            return json_error("Enter a valid email address.")
        app_id = uuid.uuid4().hex
        attachments = []
        try:
            for field in schema.get("fields") or []:
                if field.get("type") != "file_upload":
                    continue
                saved, file_error = save_field_files(
                    app.config["UPLOAD_DIR"],
                    app_id,
                    field,
                    pending_files.get(field["id"]) or [],
                )
                if file_error:
                    cleanup_application_files(app.config["UPLOAD_DIR"], app_id)
                    return json_error(file_error)
                attachments.extend(saved or [])
                answers[field["id"]] = [item["original_name"] for item in saved or []]
        except Exception:
            cleanup_application_files(app.config["UPLOAD_DIR"], app_id)
            raise
        reference = "OPH-" + secrets.token_hex(3).upper()
        now = utc_now()
        db().execute(
            """
            INSERT INTO applications (
                id, reference_id, house_id, full_name, email, phone, move_in_date, lease_term,
                occupants, pets_details, employment, monthly_income, current_address, notes,
                status, admin_notes, created_at, updated_at, answers_json, attachments_json, form_snapshot_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', '', ?, ?, ?, ?, ?)
            """,
            (
                app_id,
                reference,
                house_id or None,
                full_name or "Applicant",
                email,
                phone,
                mapped.get("move_in_date") or "",
                mapped.get("lease_term") or "",
                mapped.get("occupants"),
                mapped.get("pets_details") or "",
                mapped.get("employment") or "",
                mapped.get("monthly_income") or "",
                mapped.get("current_address") or "",
                mapped.get("notes") or "",
                now,
                now,
                json.dumps(answers),
                json.dumps(attachments),
                json.dumps(schema),
            ),
        )
        db().commit()
        renter = current_renter()
        house = house_row(house_id) if house_id else None
        fields = house_alert_fields(house) if house else [{"name": "Listing", "value": "No house selected"}]
        fields.extend(
            [
                {"name": "Applicant", "value": full_name or "Applicant", "inline": True},
                {"name": "Email", "value": email or "—", "inline": True},
                {"name": "Phone", "value": phone or "—", "inline": True},
                {"name": "Move-in date", "value": mapped.get("move_in_date") or "—", "inline": True},
                {"name": "Lease term", "value": mapped.get("lease_term") or "—", "inline": True},
                {"name": "Occupants", "value": str(mapped.get("occupants") if mapped.get("occupants") is not None else "—"), "inline": True},
                {"name": "Registered renter", "value": renter_label(renter)},
            ]
        )
        notify_discord_async("notify_application", "Rental application submitted", fields, color=0x067647)
        return jsonify({"ok": True, "reference_id": reference, "id": app_id}), 201

    @app.post("/api/chat/threads")
    def create_thread():
        payload = request.get_json(silent=True) or {}
        house_id = as_text(payload.get("house_id")) or None
        if house_id:
            house = house_row(house_id)
            if not house or house["status"] != "public":
                house_id = None
        thread_id = uuid.uuid4().hex
        token = secrets.token_urlsafe(24)
        now = utc_now()
        db().execute(
            """
            INSERT INTO chat_threads (id, token, name, email, house_id, status, unread_admin, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 'open', 0, ?, ?)
            """,
            (
                thread_id,
                token,
                as_text(payload.get("name")),
                as_text(payload.get("email")),
                house_id,
                now,
                now,
            ),
        )
        first = as_text(payload.get("message"))
        if first:
            db().execute(
                "INSERT INTO chat_messages (id, thread_id, sender, body, created_at) VALUES (?, ?, 'applicant', ?, ?)",
                (uuid.uuid4().hex, thread_id, first, now),
            )
            db().execute(
                "UPDATE chat_threads SET unread_admin = 1, updated_at = ? WHERE id = ?",
                (now, thread_id),
            )
        db().commit()
        row = db().execute("SELECT * FROM chat_threads WHERE id = ?", (thread_id,)).fetchone()
        return jsonify({"ok": True, "thread": thread_dict(row, include_messages=True)}), 201

    def thread_by_token(token):
        return db().execute("SELECT * FROM chat_threads WHERE token = ?", (token,)).fetchone()

    @app.get("/api/chat/threads/<token>/messages")
    def applicant_messages(token):
        row = thread_by_token(token)
        if not row:
            return json_error("Chat not found.", 404)
        after = as_text(request.args.get("after"))
        sql = "SELECT id, sender, body, created_at FROM chat_messages WHERE thread_id = ?"
        params = [row["id"]]
        if after:
            sql += " AND created_at > ?"
            params.append(after)
        sql += " ORDER BY created_at ASC"
        messages = [dict(item) for item in db().execute(sql, params).fetchall()]
        return jsonify(
            {
                "ok": True,
                "thread": {
                    "token": row["token"],
                    "status": row["status"],
                    "house_id": row["house_id"],
                    "name": row["name"],
                },
                "messages": messages,
            }
        )

    @app.post("/api/chat/threads/<token>/messages")
    def applicant_send(token):
        row = thread_by_token(token)
        if not row:
            return json_error("Chat not found.", 404)
        payload = request.get_json(silent=True) or {}
        body = as_text(payload.get("message") or payload.get("body"))
        if not body:
            return json_error("Message is required.")
        now = utc_now()
        if payload.get("name") or payload.get("email"):
            db().execute(
                "UPDATE chat_threads SET name = COALESCE(NULLIF(?, ''), name), email = COALESCE(NULLIF(?, ''), email) WHERE id = ?",
                (as_text(payload.get("name")), as_text(payload.get("email")), row["id"]),
            )
        db().execute(
            "INSERT INTO chat_messages (id, thread_id, sender, body, created_at) VALUES (?, ?, 'applicant', ?, ?)",
            (uuid.uuid4().hex, row["id"], body, now),
        )
        db().execute(
            "UPDATE chat_threads SET unread_admin = unread_admin + 1, status = 'open', updated_at = ? WHERE id = ?",
            (now, row["id"]),
        )
        db().commit()
        return jsonify({"ok": True}), 201

    @app.post("/api/admin/login")
    def admin_login():
        stored_hash = as_text(get_settings().get("admin_password_hash"))
        env_password = app.config["ADMIN_PASSWORD"] or os.environ.get("ADMIN_PASSWORD") or ""
        if not stored_hash and not env_password:
            return json_error("ADMIN_PASSWORD is not configured.", 503)
        payload = request.get_json(silent=True) or {}
        given = as_text(payload.get("password"))
        if not admin_password_ok(given):
            return json_error("Invalid password.", 401)
        token, exp = sign_token()
        return jsonify({"ok": True, "token": token, "expires_at": exp})

    @app.get("/api/admin/stats")
    @require_admin
    def admin_stats():
        pending = db().execute("SELECT COUNT(*) AS n FROM houses WHERE status = 'pending'").fetchone()["n"]
        houses = db().execute("SELECT COUNT(*) AS n FROM houses WHERE status IN ('public', 'delisted')").fetchone()["n"]
        public = db().execute("SELECT COUNT(*) AS n FROM houses WHERE status = 'public'").fetchone()["n"]
        new_apps = db().execute("SELECT COUNT(*) AS n FROM applications WHERE status = 'new'").fetchone()["n"]
        unread = db().execute("SELECT COALESCE(SUM(unread_admin), 0) AS n FROM chat_threads").fetchone()["n"]
        return jsonify(
            {
                "ok": True,
                "pending": pending,
                "houses": houses,
                "public": public,
                "new_applications": new_apps,
                "unread_chats": unread,
                "pending_push_requests": db().execute(
                    "SELECT COUNT(*) AS n FROM push_requests WHERE status = 'pending'"
                ).fetchone()["n"],
                "gemini_calls_today": gemini_calls_today(),
                "gemini_daily_cap": app.config["GEMINI_DAILY_CAP"],
                "gemini_configured": gemini_keys_configured(),
            }
        )

    @app.get("/api/admin/gemini-keys")
    @require_admin
    def admin_list_gemini_keys():
        return jsonify({"ok": True, "keys": list_gemini_keys_public()})

    @app.post("/api/admin/gemini-keys")
    @require_admin
    def admin_add_gemini_key():
        payload = request.get_json(silent=True) or {}
        api_key = as_text(payload.get("api_key")).strip()
        label = as_text(payload.get("label")).strip()
        set_active = payload.get("set_active") in {True, 1, "1", "true", "on", "yes"}
        if not api_key:
            return json_error("Enter a Gemini API key.")
        existing = db().execute("SELECT id FROM gemini_api_keys WHERE api_key = ?", (api_key,)).fetchone()
        if existing:
            return json_error("That Gemini API key is already configured.")
        rows = list_gemini_key_rows()
        next_pos = (max((row["position"] for row in rows), default=-1) + 1)
        now = utc_now()
        try:
            cur = db().execute(
                """
                INSERT INTO gemini_api_keys (label, api_key, position, is_active, created_at)
                VALUES (?, ?, ?, 0, ?)
                """,
                (label, api_key, next_pos, now),
            )
            db().commit()
        except sqlite3.IntegrityError:
            return json_error("That Gemini API key is already configured.")
        key_id = cur.lastrowid
        if set_active or not rows:
            set_active_gemini_key(key_id, clear_quota=True)
        LOG.info("admin added gemini key id=%s label=%s", key_id, label or "")
        created = db().execute("SELECT * FROM gemini_api_keys WHERE id = ?", (key_id,)).fetchone()
        return jsonify({"ok": True, "key": gemini_key_public(created), "keys": list_gemini_keys_public()}), 201

    @app.put("/api/admin/gemini-keys/reorder")
    @app.patch("/api/admin/gemini-keys/reorder")
    @require_admin
    def admin_reorder_gemini_keys():
        payload = request.get_json(silent=True) or {}
        ids = payload.get("ids") if isinstance(payload.get("ids"), list) else payload.get("order")
        if not isinstance(ids, list) or not ids:
            return json_error("Provide the full key order as ids.")
        try:
            ordered_ids = [int(item) for item in ids]
        except (TypeError, ValueError):
            return json_error("Key order must be a list of ids.")
        rows = list_gemini_key_rows()
        existing_ids = [row["id"] for row in rows]
        if sorted(ordered_ids) != sorted(existing_ids) or len(ordered_ids) != len(set(ordered_ids)):
            return json_error("Key order must include every configured key exactly once.")
        for index, key_id in enumerate(ordered_ids):
            db().execute("UPDATE gemini_api_keys SET position = ? WHERE id = ?", (index, key_id))
        db().commit()
        LOG.info("admin reordered gemini keys count=%s", len(ordered_ids))
        return jsonify({"ok": True, "keys": list_gemini_keys_public()})

    @app.put("/api/admin/gemini-keys/<int:key_id>/activate")
    @app.patch("/api/admin/gemini-keys/<int:key_id>/activate")
    @require_admin
    def admin_activate_gemini_key(key_id):
        payload = request.get_json(silent=True) or {}
        clear_quota = payload.get("clear_quota")
        if clear_quota is None:
            clear_quota = True
        else:
            clear_quota = clear_quota in {True, 1, "1", "true", "on", "yes"}
        row = set_active_gemini_key(key_id, clear_quota=clear_quota)
        if not row:
            return json_error("Gemini API key not found.", 404)
        LOG.info("admin activated gemini key id=%s", key_id)
        return jsonify({"ok": True, "key": gemini_key_public(row), "keys": list_gemini_keys_public()})

    @app.delete("/api/admin/gemini-keys/<int:key_id>")
    @require_admin
    def admin_delete_gemini_key(key_id):
        row = db().execute("SELECT * FROM gemini_api_keys WHERE id = ?", (key_id,)).fetchone()
        if not row:
            return json_error("Gemini API key not found.", 404)
        was_active = bool(row["is_active"])
        position = row["position"]
        db().execute("DELETE FROM gemini_api_keys WHERE id = ?", (key_id,))
        db().commit()
        remaining = db().execute(
            "SELECT * FROM gemini_api_keys ORDER BY position ASC, id ASC"
        ).fetchall()
        compact_gemini_key_positions()
        if was_active and remaining:
            nxt = next((item for item in remaining if item["position"] > position), remaining[0])
            set_active_gemini_key(nxt["id"], clear_quota=False)
        LOG.info("admin deleted gemini key id=%s", key_id)
        return jsonify({"ok": True, "keys": list_gemini_keys_public()})

    @app.post("/api/admin/lookup")
    @require_admin
    def admin_lookup():
        payload = request.get_json(silent=True) or {}
        address = payload.get("address")
        LOG.info("admin lookup request address=%s", as_text(address))
        try:
            result = lookup_and_create(address)
        except ReportParseError as exc:
            LOG.warning("admin lookup parse error address=%s error=%s", as_text(address), exc)
            return json_error(str(exc), 422, diagnostics=exc.diagnostics)
        except ValueError as exc:
            LOG.warning("admin lookup validation error address=%s error=%s", as_text(address), exc)
            return json_error(str(exc))
        except RuntimeError as exc:
            LOG.warning("admin lookup provider error address=%s error=%s", as_text(address), exc)
            return json_error(str(exc), 502)
        except Exception:
            LOG.exception("admin lookup unexpected error address=%s", as_text(address))
            return json_error("House lookup failed unexpectedly. Check server logs for details.", 500)
        return jsonify(result), 201

    @app.post("/api/admin/lookup-batch")
    @require_admin
    def admin_lookup_batch():
        payload = request.get_json(silent=True) or {}
        addresses = payload.get("addresses") or []
        if isinstance(addresses, str):
            addresses = [line.strip() for line in addresses.splitlines() if line.strip()]
        if not isinstance(addresses, list) or not addresses:
            return json_error("Provide a list of addresses.")
        LOG.info("admin lookup-batch request count=%s", len(addresses))
        results = []
        for address in addresses:
            try:
                item = lookup_and_create(address)
                results.append(
                    {
                        "address": as_text(address),
                        "ok": True,
                        "house": item["house"],
                        "photos_downloaded": item["photos_downloaded"],
                        "photos_skipped": item["photos_skipped"],
                        "warnings": item.get("warnings") or [],
                        "is_duplicate": item.get("is_duplicate"),
                        "matches": item.get("matches") or [],
                        "existing_matches": item.get("existing_matches") or [],
                        "duplicate_warning": item.get("duplicate_warning") or "",
                        "duplicate_lists": item.get("duplicate_lists") or [],
                    }
                )
            except (ValueError, RuntimeError, ReportParseError) as exc:
                LOG.warning("batch lookup failed address=%s error=%s", as_text(address), exc)
                results.append({"address": as_text(address), "ok": False, "error": str(exc)})
            except Exception:
                LOG.exception("batch lookup unexpected error address=%s", as_text(address))
                results.append(
                    {
                        "address": as_text(address),
                        "ok": False,
                        "error": "House lookup failed unexpectedly. Check server logs for details.",
                    }
                )
        succeeded = sum(1 for item in results if item["ok"])
        batch_duplicates = []
        seen_batch = []
        for address in addresses:
            info = duplicate_info_for(address, extra_houses=seen_batch)
            if info["is_duplicate"]:
                batch_duplicates.append({"address": as_text(address), **info})
            seen_batch.append(
                {
                    "id": f"batch:{len(seen_batch)}",
                    "title": as_text(address),
                    "address": as_text(address),
                    "city": "",
                    "state": resolve_house_state("", as_text(address)),
                    "zip_code": "",
                    "status": "pending",
                    "list_name": "this batch",
                }
            )
        return jsonify(
            {
                "ok": True,
                "results": results,
                "succeeded": succeeded,
                "failed": len(results) - succeeded,
                "duplicates": batch_duplicates,
                "is_duplicate": bool(batch_duplicates),
            }
        )

    def read_duplicate_check_addresses():
        payload = request.get_json(silent=True) or {}
        addresses = []
        if request.method == "GET":
            raw = request.args.get("address") or request.args.get("addresses") or ""
            addresses = [part.strip() for part in str(raw).split("\n") if part.strip()]
            if request.args.get("address") and "," in request.args.get("address") and "\n" not in request.args.get("address"):
                addresses = [request.args.get("address").strip()]
        else:
            if payload.get("address"):
                addresses.append(payload.get("address"))
            extra = payload.get("addresses") or []
            if isinstance(extra, str):
                extra = [line.strip() for line in extra.splitlines() if line.strip()]
            addresses.extend(extra)
        report_text = ""
        if request.method != "GET":
            report_text = as_text(payload.get("text") or payload.get("report") or "")
        if report_text:
            try:
                items, _diagnostics, _fmt = houses_from_import(payload, report_text, as_text(payload.get("format")))
            except Exception:
                items = []
            for item in items:
                if isinstance(item, dict):
                    address = as_text(item.get("address") or item.get("NORMALIZED_ADDRESS") or item.get("INPUT_ADDRESS") or item.get("title"))
                    if address:
                        addresses.append(address)
        cleaned = []
        for item in addresses:
            text = as_text(item)
            if text:
                cleaned.append(text)
        return cleaned, payload

    def duplicate_check_response(addresses, payload=None):
        payload = payload or {}
        city = as_text(payload.get("city") or request.args.get("city"))
        zip_code = as_text(payload.get("zip_code") or request.args.get("zip_code"))
        state = as_text(payload.get("state") or request.args.get("state"))
        exclude_id = as_text(payload.get("exclude_id") or request.args.get("exclude_id"))
        if not addresses:
            return json_error("Provide an address or a list of addresses.")
        results = []
        seen_batch = []
        for address in addresses:
            info = duplicate_info_for(
                address,
                city if len(addresses) == 1 else "",
                zip_code if len(addresses) == 1 else "",
                state if len(addresses) == 1 else "",
                exclude_id=exclude_id,
                extra_houses=seen_batch,
            )
            results.append({"address": address, **info})
            seen_batch.append(
                {
                    "id": f"batch:{len(seen_batch)}",
                    "title": address,
                    "address": address,
                    "city": city if len(addresses) == 1 else "",
                    "state": resolve_house_state(state, address, city, zip_code=zip_code),
                    "zip_code": zip_code if len(addresses) == 1 else "",
                    "status": "pending",
                    "list_name": "this batch",
                }
            )
        matches = []
        for item in results:
            matches.extend(item.get("matches") or [])
        summary = duplicate_fields(matches)
        first = results[0]
        body = {
            "ok": True,
            "is_duplicate": any(item["is_duplicate"] for item in results),
            "matches": first["matches"] if len(results) == 1 else matches,
            "existing_matches": first["existing_matches"] if len(results) == 1 else matches,
            "duplicate_warning": first["duplicate_warning"] if len(results) == 1 else summary["duplicate_warning"],
            "duplicate_lists": first["duplicate_lists"] if len(results) == 1 else summary["duplicate_lists"],
            "results": results,
        }
        return jsonify(body)

    @app.get("/api/admin/houses/check-duplicate")
    @app.post("/api/admin/houses/check-duplicate")
    @app.get("/api/houses/check-duplicate")
    @app.post("/api/houses/check-duplicate")
    @require_admin
    def admin_check_duplicate():
        addresses, payload = read_duplicate_check_addresses()
        return duplicate_check_response(addresses, payload)

    @app.get("/api/admin/houses")
    @require_admin
    def admin_list_houses():
        status = as_text(request.args.get("status"))
        q = as_text(request.args.get("q")).lower()
        sql = "SELECT * FROM houses"
        params = []
        if status:
            if status not in HOUSE_STATUSES:
                return json_error("Invalid status filter.")
            sql += " WHERE status = ?"
            params.append(status)
        sql += " ORDER BY updated_at DESC"
        rows = db().execute(sql, params).fetchall()
        houses = [admin_house_payload(row) for row in rows]
        if q:
            houses = [
                house
                for house in houses
                if q
                in " ".join(
                    [
                        house.get("title") or "",
                        house.get("address") or "",
                        house.get("city") or "",
                        house.get("zip_code") or "",
                    ]
                ).lower()
            ]
        houses = list_houses_payload(houses, admin=True)
        return jsonify({"ok": True, "houses": houses, "count": len(houses)})

    @app.post("/api/admin/houses")
    @require_admin
    def admin_create_house():
        payload = request.get_json(silent=True) or {}
        status = as_text(payload.get("status")) or "pending"
        if status not in {"pending", "delisted"}:
            return json_error("Manual houses can start as pending or delisted.")
        fields = {field: payload.get(field) for field in HOUSE_FIELDS if field != "status"}
        fields["amenities"] = as_amenities(payload.get("amenities"))
        for field in NUMERIC_FIELDS:
            fields[field] = as_number(payload.get(field))
        fields["state"] = resolve_house_state(
            as_text(payload.get("state")),
            fields.get("address"),
            fields.get("city"),
            zip_code=fields.get("zip_code"),
        )
        fields["photos"] = []
        fields["photo_urls"] = as_url_list(payload.get("photo_urls"))
        fields["rent_comparisons"] = rent_comparisons_from_fields(payload)
        for field in ("title", "neighborhood", "pet_policy", "parking", "lease_term", "description"):
            if field in fields:
                fields[field] = sanitize_renter_facing_text(as_text(fields.get(field)))
        fields["amenities"] = sanitize_renter_facing_list(fields.get("amenities") or [])
        prior = duplicate_info_for(
            fields.get("address"),
            fields.get("city"),
            fields.get("zip_code"),
            fields.get("state"),
        )
        row = insert_house(fields, status=status)
        source_urls = select_single_source_image_urls(fields.get("photo_urls") or [])
        if source_urls:
            schedule_house_image_cache([{"house_id": row["id"], "photo_urls": source_urls}])
        house = admin_house_payload(house_row(row["id"]))
        return jsonify({"ok": True, "house": house, **prior}), 201

    @app.get("/api/admin/houses/<house_id>")
    @require_admin
    def admin_get_house(house_id):
        row = house_row(house_id)
        if not row:
            return json_error("House not found.", 404)
        return jsonify({"ok": True, "house": admin_house_payload(row)})

    @app.put("/api/admin/houses/<house_id>")
    @require_admin
    def admin_update_house(house_id):
        row = house_row(house_id)
        if not row:
            return json_error("House not found.", 404)
        payload = request.get_json(silent=True) or {}
        try:
            updated = apply_house_updates(row, payload)
        except ValueError as exc:
            return json_error(str(exc))
        return jsonify({"ok": True, "house": admin_house_payload(updated)})

    @app.delete("/api/admin/houses/<house_id>")
    @require_admin
    def admin_delete_house(house_id):
        row = house_row(house_id)
        if not row:
            return json_error("House not found.", 404)
        photos = json.loads(row["photos"] or "[]")
        db().execute("DELETE FROM houses WHERE id = ?", (house_id,))
        db().commit()
        cleanup_photos(photos)
        return jsonify({"ok": True})

    def parse_id_list(payload):
        ids = payload.get("ids") or payload.get("house_ids") or []
        if isinstance(ids, str):
            ids = [item.strip() for item in ids.split(",") if item.strip()]
        if not isinstance(ids, list):
            return []
        cleaned = []
        for item in ids:
            house_id = as_text(item)
            if house_id and house_id not in cleaned:
                cleaned.append(house_id)
        return cleaned

    @app.post("/api/admin/houses/bulk-approve")
    @require_admin
    def admin_bulk_approve():
        payload = request.get_json(silent=True) or {}
        ids = parse_id_list(payload)
        if not ids:
            return json_error("Select at least one house.")
        publish = bool(payload.get("publish"))
        status = "public" if publish else "delisted"
        updated = []
        skipped = []
        for house_id in ids:
            row = house_row(house_id)
            if not row:
                skipped.append({"id": house_id, "reason": "not found"})
                continue
            if row["status"] != "pending":
                skipped.append({"id": house_id, "reason": "not pending"})
                continue
            db().execute(
                "UPDATE houses SET status = ?, updated_at = ? WHERE id = ?",
                (status, utc_now(), house_id),
            )
            updated.append(house_id)
        db().commit()
        return jsonify({"ok": True, "updated": updated, "skipped": skipped, "count": len(updated)})

    @app.post("/api/admin/houses/bulk-status")
    @require_admin
    def admin_bulk_status():
        payload = request.get_json(silent=True) or {}
        ids = parse_id_list(payload)
        status = as_text(payload.get("status")) or "public"
        if not ids:
            return json_error("Select at least one house.")
        if status not in {"public", "delisted"}:
            return json_error("Status must be public or delisted.")
        updated = []
        skipped = []
        for house_id in ids:
            row = house_row(house_id)
            if not row:
                skipped.append({"id": house_id, "reason": "not found"})
                continue
            if row["status"] == "pending":
                skipped.append({"id": house_id, "reason": "pending"})
                continue
            db().execute(
                "UPDATE houses SET status = ?, updated_at = ? WHERE id = ?",
                (status, utc_now(), house_id),
            )
            updated.append(house_id)
        db().commit()
        return jsonify({"ok": True, "updated": updated, "skipped": skipped, "count": len(updated)})

    @app.get("/api/admin/ai-prompt")
    @require_admin
    def admin_ai_prompt():
        raw = as_text(request.args.get("addresses") or request.args.get("address"))
        addresses = [line.strip() for line in raw.replace(",", "\n").splitlines() if line.strip()]
        requested_state = as_text(request.args.get("state"))
        prompt_state = prompt_state_for_addresses(addresses, requested_state)
        templates = load_prompt_templates()
        template = templates[prompt_state]
        if not addresses:
            return jsonify(
                {
                    "ok": True,
                    "mode": "template",
                    "addresses": [],
                    "state": prompt_state,
                    "templates": templates,
                    "template": template,
                    "prompt": template,
                }
            )
        return jsonify(
            {
                "ok": True,
                "mode": "multiple" if len(addresses) > 1 else "single",
                "addresses": addresses,
                "state": prompt_state,
                "templates": templates,
                "template": template,
                "prompt": house_info_prompt(addresses, prompt_state),
            }
        )

    @app.post("/api/admin/ai-prompt")
    @require_admin
    def admin_ai_prompt_post():
        payload = request.get_json(silent=True) or {}
        addresses = payload.get("addresses") or []
        if isinstance(addresses, str):
            addresses = [line.strip() for line in addresses.splitlines() if line.strip()]
        if payload.get("address"):
            addresses = [payload.get("address")] + list(addresses)
        addresses = [as_text(item) for item in addresses if as_text(item)]
        if not addresses:
            return json_error("Provide one or more addresses.")
        prompt_state = prompt_state_for_addresses(addresses, payload.get("state"))
        prompt = house_info_prompt(addresses, prompt_state)
        LOG.info(
            "generated house-info prompt addresses=%s state=%s chars=%s",
            len(addresses),
            prompt_state,
            len(prompt),
        )
        return jsonify(
            {
                "ok": True,
                "mode": "multiple" if len(addresses) > 1 else "single",
                "addresses": addresses,
                "state": prompt_state,
                "prompt": prompt,
            }
        )

    def import_status_from(value):
        status = as_text(value).lower() or "pending"
        if status in {"list", "house_list", "houses", "delisted", "unlisted"}:
            return "delisted"
        if status == "pending":
            return "pending"
        raise ValueError("Import destination must be pending review or the house list.")

    def read_import_request():
        status = "pending"
        text = ""
        payload = None
        uploaded_name = ""
        if request.files:
            storage = request.files.get("file") or request.files.get("report") or request.files.get("txt")
            if storage:
                uploaded_name = storage.filename or "upload.txt"
                data = storage.read(MAX_REPORT_BYTES + 1)
                if len(data) > MAX_REPORT_BYTES:
                    raise ValueError("The uploaded report is too large. Use a .txt file under 2 MB.")
                text = data.decode("utf-8-sig", errors="replace")
                status = request.form.get("status") or request.form.get("destination") or status
                LOG.info("import upload filename=%s bytes=%s", uploaded_name, len(data))
        if not text:
            payload = request.get_json(silent=True)
            if payload is None:
                raw = request.get_data(as_text=True)
                payload = raw if raw else {}
            if isinstance(payload, dict):
                status = payload.get("status") or payload.get("destination") or status
                text = payload.get("text") or payload.get("report") or payload.get("json") or ""
        requested_format = "report" if uploaded_name else ""
        if request.files:
            requested_format = as_text(request.form.get("format")) or requested_format
        if isinstance(payload, dict):
            requested_format = requested_format or as_text(payload.get("format"))
        return payload, text, import_status_from(status), uploaded_name, requested_format.lower()

    def houses_from_import(payload, text, requested_format=""):
        diagnostics = {"warnings": [], "errors": [], "properties": []}
        source = text if isinstance(text, str) and text.strip() else ""
        if requested_format in {"report", "txt", "text"}:
            if not source:
                raise ValueError("Paste a Florida or California rental .txt report or upload the address-named .txt file.")
            if not looks_like_rental_report(source):
                raise ValueError(
                    "This does not look like a Florida or California rental .txt report. "
                    "Paste the report starting with ===BEGIN_CALIFORNIA_RENTAL_REPORT===, or switch to JSON import."
                )
            parsed = parse_rental_report(source)
            return parsed["houses"], parsed["diagnostics"], "report"
        if requested_format == "json":
            if not source and not isinstance(payload, (dict, list)):
                raise ValueError("Paste a house JSON object or a JSON list of houses.")
            if source:
                items = parse_json_houses(source)
                return items, diagnostics, "json"
        if source and looks_like_rental_report(source):
            parsed = parse_rental_report(source)
            return parsed["houses"], parsed["diagnostics"], "report"
        if source:
            items = parse_json_houses(source)
            return items, diagnostics, "json"
        if isinstance(payload, list):
            return payload, diagnostics, "json"
        if isinstance(payload, dict):
            if isinstance(payload.get("houses"), list) and not (
                payload.get("address") or payload.get("title") or payload.get("text")
            ):
                return payload.get("houses"), diagnostics, "json"
            nested = payload.get("json") or payload.get("text") or payload.get("report") or ""
            if nested:
                return houses_from_import(None, nested if isinstance(nested, str) else json.dumps(nested))
            if payload.get("address") or payload.get("title"):
                return [payload], diagnostics, "json"
        if isinstance(payload, str) and payload.strip():
            return houses_from_import(None, payload)
        raise ValueError("Paste a Florida or California rental .txt report, a house JSON object, or a JSON list of houses.")

    def public_api_base_url():
        configured = as_text(app.config.get("PUBLIC_API_URL") or os.environ.get("PUBLIC_API_URL")).rstrip("/")
        if configured:
            parsed = urlparse(configured if "://" in configured else "https://" + configured)
            if parsed.scheme in {"http", "https"} and parsed.netloc:
                return f"{parsed.scheme}://{parsed.netloc}"
        return request.host_url.rstrip("/")

    def admin_push_base_url():
        site = public_site_url().rstrip("/") + "/"
        return site + "admin/"

    def ensure_push_token():
        settings = get_settings()
        token = as_text(settings.get("ai_push_token"))
        if token:
            return token
        token = secrets.token_urlsafe(24)
        set_setting("ai_push_token", token)
        db().commit()
        return token

    def push_enabled():
        return normalize_flag(get_settings().get("ai_push_enabled", "1")) == "1"

    def push_config_payload():
        token = ensure_push_token()
        endpoint = public_api_base_url() + "/api/ingest/" + token
        return {
            "ok": True,
            "enabled": push_enabled(),
            "token": token,
            "endpoint_url": endpoint,
            "admin_push_base_url": admin_push_base_url(),
        }

    def parse_json_blob(raw):
        try:
            return json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            return None

    def houses_from_push_payload(payload, text=""):
        source_text = text if isinstance(text, str) else ""
        body = payload
        if isinstance(payload, dict):
            nested = extract_report_text(payload)
            if nested:
                source_text = nested
            elif isinstance(payload.get("houses"), list):
                items, diagnostics, source_format = houses_from_import(payload, "", "json")
                return items, diagnostics, source_format, json.dumps(payload)
        if isinstance(payload, list):
            items, diagnostics, source_format = houses_from_import(payload, "", "json")
            return items, diagnostics, source_format, json.dumps(payload)
        if source_text.strip():
            parsed_json = parse_json_blob(source_text)
            if isinstance(parsed_json, dict) and (
                extract_report_text(parsed_json) or isinstance(parsed_json.get("houses"), list)
            ):
                return houses_from_push_payload(parsed_json, extract_report_text(parsed_json))
            items, diagnostics, source_format = houses_from_import(
                parsed_json if parsed_json is not None else None,
                source_text,
            )
            stored = source_text
            return items, diagnostics, source_format, stored
        raise ValueError(FORMAT_HELP)

    def preview_house(item, source_format):
        fallback = as_text((item or {}).get("address") or (item or {}).get("title"))
        fields = item if source_format == "report" else normalize_lookup(item if isinstance(item, dict) else {}, fallback)
        photo_urls = fields.get("photo_urls") or []
        if not isinstance(photo_urls, list):
            photo_urls = []
        return {
            "address": as_text(fields.get("address") or fallback),
            "title": as_text(fields.get("title") or fallback),
            "city": as_text(fields.get("city")),
            "zip_code": as_text(fields.get("zip_code")),
            "state": resolve_house_state(
                fields.get("state"),
                fields.get("address") or fallback,
                fields.get("city"),
                zip_code=fields.get("zip_code"),
            ),
            "rent_price": fields.get("rent_price"),
            "beds": fields.get("beds"),
            "baths": fields.get("baths"),
            "photo_count": len(photo_urls),
            "photo_urls": photo_urls,
        }

    def build_parsed_summary(items, source_format, diagnostics=None):
        houses = []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            preview = preview_house(item, source_format)
            prior = duplicate_info_for(
                preview.get("address"),
                preview.get("city"),
                preview.get("zip_code"),
                preview.get("state"),
            )
            preview.update(prior)
            houses.append(preview)
        return {
            "count": len(houses),
            "format": source_format,
            "houses": houses,
            "warnings": list((diagnostics or {}).get("warnings") or []),
        }

    def enrich_push_summary(summary):
        data = dict(summary or {})
        houses = []
        for item in data.get("houses") or []:
            preview = dict(item)
            prior = duplicate_info_for(
                preview.get("address"),
                preview.get("city"),
                preview.get("zip_code"),
                preview.get("state"),
            )
            preview.update(prior)
            houses.append(preview)
        data["houses"] = houses
        data["count"] = len(houses)
        data["duplicate_count"] = sum(1 for item in houses if item.get("is_duplicate"))
        return data

    def push_request_row(request_id):
        return db().execute("SELECT * FROM push_requests WHERE id = ?", (request_id,)).fetchone()

    def push_request_payload(row, live_duplicates=False):
        try:
            summary = json.loads(row["parsed_summary_json"] or "{}")
        except json.JSONDecodeError:
            summary = {}
        if live_duplicates and row["status"] == "pending":
            summary = enrich_push_summary(summary)
        try:
            imported_ids = json.loads(row["imported_house_ids_json"] or "[]")
        except json.JSONDecodeError:
            imported_ids = []
        houses = summary.get("houses") or []
        return {
            "id": row["id"],
            "source_type": row["source_type"],
            "source_label": row["source_label"],
            "source_url": row["source_url"],
            "raw_text": row["raw_text"],
            "parsed_summary": summary,
            "parsed_summary_json": row["parsed_summary_json"],
            "houses": houses,
            "houses_detected": summary.get("count") or len(houses),
            "status": row["status"],
            "imported_house_ids": imported_ids,
            "imported_house_ids_json": row["imported_house_ids_json"],
            "note": row["note"],
            "created_at": row["created_at"],
            "decided_at": row["decided_at"],
        }

    def save_push_request(source_type, source_label, source_url, raw_text, items, diagnostics, source_format):
        if source_type not in PUSH_SOURCE_TYPES:
            source_type = "ai_webhook"
        if not items:
            raise ValueError(FORMAT_HELP)
        summary = build_parsed_summary(items, source_format, diagnostics)
        request_id = uuid.uuid4().hex
        now = utc_now()
        db().execute(
            """
            INSERT INTO push_requests (
                id, source_type, source_label, source_url, raw_text, parsed_summary_json,
                status, imported_house_ids_json, note, created_at, decided_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'pending', '[]', '', ?, '')
            """,
            (
                request_id,
                source_type,
                as_text(source_label)[:120],
                as_text(source_url)[:500],
                raw_text if isinstance(raw_text, str) else json.dumps(raw_text),
                json.dumps(summary),
                now,
            ),
        )
        db().commit()
        row = push_request_row(request_id)
        LOG.info(
            "queued push request id=%s source_type=%s houses=%s",
            request_id,
            source_type,
            summary.get("count"),
        )
        return row, summary

    def import_house_items(items, diagnostics, source_format, status="pending", skip_duplicates=False):
        created = []
        skipped = []
        errors = list((diagnostics or {}).get("errors") or [])
        warnings = list((diagnostics or {}).get("warnings") or [])
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                errors.append({"index": index, "error": "Each house must be a JSON object or parsed report property."})
                continue
            fallback = as_text(item.get("address") or item.get("title")) or f"Imported house {index + 1}"
            try:
                fields = item if source_format == "report" else normalize_lookup(item, fallback)
                prior = duplicate_info_for(
                    fields.get("address") or fallback,
                    fields.get("city"),
                    fields.get("zip_code"),
                    fields.get("state"),
                )
                if skip_duplicates and prior["is_duplicate"]:
                    skipped.append(
                        {
                            "index": index,
                            "address": fields.get("address") or fallback,
                            **prior,
                        }
                    )
                    if prior["duplicate_warning"] and prior["duplicate_warning"] not in warnings:
                        warnings.append(prior["duplicate_warning"])
                    continue
                source_urls = select_single_source_image_urls(fields.get("photo_urls") or [])
                fields["photo_urls"] = source_urls
                fields["photos"] = []
                row = insert_house(fields, status=status)
                created.append(
                    {
                        "house": admin_house_payload(row),
                        "warnings": item.get("warnings") or [],
                        "photo_urls": source_urls,
                        **prior,
                    }
                )
                if prior["is_duplicate"] and prior["duplicate_warning"] not in warnings:
                    warnings.append(prior["duplicate_warning"])
            except Exception as exc:
                LOG.exception("import failed for item index=%s address=%s", index, fallback)
                errors.append({"index": index, "address": fallback, "error": str(exc)})
        cache_results = schedule_house_image_cache(
            [{"house_id": item["house"]["id"], "photo_urls": item.get("photo_urls") or []} for item in created]
        )
        refreshed = []
        for item in created:
            house_id = item["house"]["id"]
            photos, skipped_photos, caching = cache_results.get(house_id, ([], [], False))
            house = admin_house_payload(house_row(house_id))
            image_info = image_import_summary(photos, skipped_photos, item.get("photo_urls") or [])
            if caching:
                image_info["image_status"] = "Caching photos in the background"
                image_info["no_images_found"] = False
                image_info["image_cache_status"] = "caching"
            refreshed.append(
                {
                    "house": house,
                    "warnings": item.get("warnings") or [],
                    "is_duplicate": item.get("is_duplicate"),
                    "matches": item.get("matches") or [],
                    "existing_matches": item.get("existing_matches") or [],
                    "duplicate_warning": item.get("duplicate_warning") or "",
                    "duplicate_lists": item.get("duplicate_lists") or [],
                    **image_info,
                }
            )
        return refreshed, errors, warnings, skipped

    def fetch_public_text(url):
        normalized = normalize_public_paste_url(url)
        safe_url = assert_safe_fetch_url(normalized)
        req = Request(
            safe_url,
            headers={
                "User-Agent": BROWSER_UA,
                "Accept": "text/plain, application/json, text/markdown, */*;q=0.8",
            },
        )
        try:
            with urlopen(req, timeout=PUSH_FETCH_TIMEOUT) as resp:
                final_url = ""
                if hasattr(resp, "geturl"):
                    final_url = resp.geturl() or ""
                if final_url:
                    assert_safe_fetch_url(final_url)
                status = int(getattr(resp, "status", 200) or 200)
                data = resp.read(MAX_PUSH_BYTES + 1)
        except HTTPError as exc:
            raise ValueError(f"Could not fetch that URL (HTTP {exc.code}).") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ValueError("Could not fetch that public URL. Check the link and try again.") from exc
        if status != 200:
            raise ValueError(f"Could not fetch that URL (HTTP {status}).")
        if len(data) > MAX_PUSH_BYTES:
            raise ValueError("That public URL is larger than the 2 MB limit.")
        text = data.decode("utf-8-sig", errors="replace")
        if not text.strip():
            raise ValueError("That public URL returned empty text.")
        return text, safe_url

    def read_ingest_body():
        raw = request.get_data(cache=True) or b""
        if len(raw) > MAX_PUSH_BYTES:
            raise OverflowError("The push payload is too large. Keep it under 2 MB.")
        content_type = (request.content_type or "").split(";")[0].strip().lower()
        text = raw.decode("utf-8-sig", errors="replace")
        payload = None
        if content_type == "application/json" or (text.strip().startswith("{") or text.strip().startswith("[")):
            payload = parse_json_blob(text)
            if payload is None and content_type == "application/json":
                raise ValueError("The JSON payload could not be parsed. " + FORMAT_HELP)
        if payload is None:
            payload = text
        return payload, text

    def ingest_token_from_request(path_token=""):
        if path_token:
            return as_text(path_token)
        header_token = as_text(request.headers.get("X-OpenPorch-Push-Token"))
        if header_token:
            return header_token
        auth = request.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        return ""

    def reject_ingest_auth(path_token=""):
        if not push_enabled():
            return json_error("Incoming AI push is disabled.", 403)
        expected = ensure_push_token()
        given = ingest_token_from_request(path_token)
        if not tokens_match(given, expected):
            return json_error("Invalid push token.", 404)
        return None

    @app.post("/api/admin/import")
    @require_admin
    def admin_import_houses():
        uploaded_name = ""
        try:
            payload, text, status, uploaded_name, requested_format = read_import_request()
            items, diagnostics, source_format = houses_from_import(payload, text, requested_format)
        except ReportParseError as exc:
            LOG.warning("import parse error filename=%s error=%s", uploaded_name, exc)
            return json_error(str(exc), 422, diagnostics=exc.diagnostics)
        except (ValueError, json.JSONDecodeError) as exc:
            LOG.warning("import validation error: %s", exc)
            return json_error(str(exc), 400)
        except Exception:
            LOG.exception("import unexpected read/parse error")
            return json_error("Could not read the import payload. Check server logs for details.", 500)
        if not items:
            return json_error("No houses found in the pasted data.", diagnostics=diagnostics)
        LOG.info(
            "import start format=%s count=%s status=%s filename=%s",
            source_format,
            len(items),
            status,
            uploaded_name,
        )
        created, errors, warnings, _skipped = import_house_items(
            items, diagnostics, source_format, status=status, skip_duplicates=False
        )
        if not created:
            return json_error(
                "No houses could be imported.",
                422,
                errors=errors,
                warnings=warnings,
                diagnostics=diagnostics,
            )
        houses_without_images = sum(1 for item in created if item.get("no_images_found"))
        LOG.info(
            "import complete created=%s errors=%s warnings=%s no_images=%s",
            len(created),
            len(errors),
            len(warnings),
            houses_without_images,
        )
        return jsonify(
            {
                "ok": True,
                "created": created,
                "errors": errors,
                "warnings": warnings,
                "diagnostics": diagnostics,
                "count": len(created),
                "houses_without_images": houses_without_images,
                "image_status": (
                    "Caching photos in the background"
                    if any(item.get("image_cache_status") == "caching" for item in created)
                    else (
                        "No images found"
                        if houses_without_images == len(created)
                        else (
                            f"{houses_without_images} house(s) added with No images found"
                            if houses_without_images
                            else "Images downloaded for imported houses"
                        )
                    )
                ),
                "image_cache_status": (
                    "caching"
                    if any(item.get("image_cache_status") == "caching" for item in created)
                    else "ready"
                ),
                "status": status,
                "format": source_format,
                "duplicates": [
                    {
                        "address": item["house"].get("address"),
                        "is_duplicate": item.get("is_duplicate"),
                        "matches": item.get("matches") or [],
                        "existing_matches": item.get("existing_matches") or [],
                        "duplicate_warning": item.get("duplicate_warning") or "",
                        "duplicate_lists": item.get("duplicate_lists") or [],
                    }
                    for item in created
                    if item.get("is_duplicate")
                ],
                "is_duplicate": any(item.get("is_duplicate") for item in created),
            }
        ), 201

    @app.get("/api/admin/push-config")
    @require_admin
    def admin_get_push_config():
        return jsonify(push_config_payload())

    @app.post("/api/admin/push-config")
    @require_admin
    def admin_update_push_config():
        payload = request.get_json(silent=True) or {}
        if "enabled" in payload:
            set_setting("ai_push_enabled", normalize_flag(payload.get("enabled")))
        if payload.get("rotate") in {True, 1, "1", "true", "yes", "on"}:
            set_setting("ai_push_token", secrets.token_urlsafe(24))
        db().commit()
        return jsonify(push_config_payload())

    @app.get("/api/admin/push-requests")
    @require_admin
    def admin_list_push_requests():
        status = as_text(request.args.get("status") or "pending").lower() or "pending"
        if status not in PUSH_STATUSES and status != "all":
            return json_error("status must be pending, accepted, rejected, or all.")
        if status == "all":
            rows = db().execute("SELECT * FROM push_requests ORDER BY created_at DESC, id DESC").fetchall()
        else:
            rows = db().execute(
                "SELECT * FROM push_requests WHERE status = ? ORDER BY created_at DESC, id DESC",
                (status,),
            ).fetchall()
        pending_count = db().execute(
            "SELECT COUNT(*) AS n FROM push_requests WHERE status = 'pending'"
        ).fetchone()["n"]
        return jsonify(
            {
                "ok": True,
                "status": status,
                "pending_count": pending_count,
                "requests": [push_request_payload(row, live_duplicates=True) for row in rows],
            }
        )

    @app.post("/api/admin/push-requests/fetch-url")
    @require_admin
    def admin_fetch_push_url():
        payload = request.get_json(silent=True) or {}
        url = as_text(payload.get("url") or payload.get("source_url"))
        if not url:
            return json_error("Provide a public http(s) URL.")
        try:
            text, fetched_url = fetch_public_text(url)
            items, diagnostics, source_format, stored = houses_from_push_payload(text, text)
            row, summary = save_push_request(
                "public_url",
                source_label_from(payload, urlparse(fetched_url).hostname or "Public URL"),
                fetched_url,
                stored,
                items,
                diagnostics,
                source_format,
            )
        except ReportParseError as exc:
            return json_error(str(exc), 400, diagnostics=exc.diagnostics, hint=FORMAT_HELP)
        except (ValueError, json.JSONDecodeError) as exc:
            return json_error(str(exc), 400, hint=FORMAT_HELP)
        except Exception:
            LOG.exception("fetch-url push failed url=%s", url)
            return json_error("Could not fetch or parse that public URL.", 400, hint=FORMAT_HELP)
        return jsonify(
            {
                "ok": True,
                "request": push_request_payload(row, live_duplicates=True),
                "request_id": row["id"],
                "status": "pending",
                "houses_detected": summary.get("count") or 0,
            }
        ), 201

    @app.post("/api/admin/push-requests/from-link")
    @require_admin
    def admin_push_from_link():
        payload = request.get_json(silent=True) or {}
        raw_push = payload.get("push") or payload.get("payload") or payload.get("hash") or ""
        decoded = {}
        if raw_push:
            try:
                decoded = decode_push_link_payload(raw_push)
            except ValueError as exc:
                return json_error(str(exc), 400, hint=FORMAT_HELP)
        merged = dict(decoded)
        merged.update({key: value for key, value in payload.items() if key not in {"push", "payload", "hash"} and value not in (None, "")})
        try:
            items, diagnostics, source_format, stored = houses_from_push_payload(
                merged,
                extract_report_text(merged) or as_text(merged.get("report_text")),
            )
            row, summary = save_push_request(
                "prompt_link",
                source_label_from(merged, "1-Click Prompt Link"),
                source_url_from(merged),
                stored,
                items,
                diagnostics,
                source_format,
            )
        except ReportParseError as exc:
            return json_error(str(exc), 400, diagnostics=exc.diagnostics, hint=FORMAT_HELP)
        except (ValueError, json.JSONDecodeError) as exc:
            return json_error(str(exc), 400, hint=FORMAT_HELP)
        return jsonify(
            {
                "ok": True,
                "request": push_request_payload(row, live_duplicates=True),
                "request_id": row["id"],
                "status": "pending",
                "houses_detected": summary.get("count") or 0,
            }
        ), 201

    @app.post("/api/admin/push-requests/<request_id>/accept")
    @require_admin
    def admin_accept_push_request(request_id):
        row = push_request_row(request_id)
        if not row:
            return json_error("Push request not found.", 404)
        if row["status"] != "pending":
            return json_error("Only pending push requests can be accepted.", 409)
        payload = request.get_json(silent=True) or {}
        skip_duplicates = payload.get("skip_duplicates", True)
        if skip_duplicates in {False, 0, "0", "false", "off", "no"}:
            skip_duplicates = False
        else:
            skip_duplicates = True
        try:
            stored_summary = json.loads(row["parsed_summary_json"] or "{}")
        except json.JSONDecodeError:
            stored_summary = {}
        requested_format = as_text(stored_summary.get("format"))
        try:
            parsed_json = parse_json_blob(row["raw_text"])
            items, diagnostics, source_format = houses_from_import(
                parsed_json if isinstance(parsed_json, (dict, list)) else None,
                row["raw_text"],
                requested_format,
            )
        except ReportParseError as exc:
            return json_error(str(exc), 422, diagnostics=exc.diagnostics)
        except (ValueError, json.JSONDecodeError) as exc:
            return json_error(str(exc), 400)
        created, errors, warnings, skipped = import_house_items(
            items,
            diagnostics,
            source_format,
            status="pending",
            skip_duplicates=skip_duplicates,
        )
        if not created and not skipped:
            return json_error("No houses could be imported from this push request.", 422, errors=errors, warnings=warnings)
        imported_ids = [item["house"]["id"] for item in created]
        db().execute(
            """
            UPDATE push_requests
            SET status = 'accepted', imported_house_ids_json = ?, decided_at = ?, note = ?
            WHERE id = ?
            """,
            (json.dumps(imported_ids), utc_now(), as_text(payload.get("note")), request_id),
        )
        db().commit()
        updated = push_request_row(request_id)
        houses_without_images = sum(1 for item in created if item.get("no_images_found"))
        return jsonify(
            {
                "ok": True,
                "request": push_request_payload(updated),
                "created": created,
                "houses": [item["house"] for item in created],
                "skipped_duplicates": skipped,
                "errors": errors,
                "warnings": warnings,
                "count": len(created),
                "houses_without_images": houses_without_images,
                "status": "accepted",
                "skip_duplicates": skip_duplicates,
            }
        )

    @app.post("/api/admin/push-requests/<request_id>/reject")
    @require_admin
    def admin_reject_push_request(request_id):
        row = push_request_row(request_id)
        if not row:
            return json_error("Push request not found.", 404)
        if row["status"] != "pending":
            return json_error("Only pending push requests can be rejected.", 409)
        payload = request.get_json(silent=True) or {}
        db().execute(
            "UPDATE push_requests SET status = 'rejected', note = ?, decided_at = ? WHERE id = ?",
            (as_text(payload.get("note")), utc_now(), request_id),
        )
        db().commit()
        return jsonify({"ok": True, "request": push_request_payload(push_request_row(request_id)), "status": "rejected"})

    @app.delete("/api/admin/push-requests/<request_id>")
    @require_admin
    def admin_delete_push_request(request_id):
        row = push_request_row(request_id)
        if not row:
            return json_error("Push request not found.", 404)
        db().execute("DELETE FROM push_requests WHERE id = ?", (request_id,))
        db().commit()
        return jsonify({"ok": True, "deleted": request_id})

    def handle_ingest(path_token=""):
        denied = reject_ingest_auth(path_token)
        if denied:
            return denied
        try:
            payload, text = read_ingest_body()
            items, diagnostics, source_format, stored = houses_from_push_payload(payload, text)
            label = source_label_from(payload if isinstance(payload, dict) else {}, "AI webhook")
            source_url = source_url_from(payload if isinstance(payload, dict) else {})
            row, summary = save_push_request(
                "ai_webhook",
                label,
                source_url,
                stored,
                items,
                diagnostics,
                source_format,
            )
        except OverflowError as exc:
            return json_error(str(exc), 413, hint=FORMAT_HELP)
        except ReportParseError as exc:
            return json_error(str(exc), 400, diagnostics=exc.diagnostics, hint=FORMAT_HELP)
        except (ValueError, json.JSONDecodeError) as exc:
            return json_error(str(exc) or FORMAT_HELP, 400, hint=FORMAT_HELP)
        except Exception:
            LOG.exception("ingest failed")
            return json_error("Could not read the push payload. " + FORMAT_HELP, 400, hint=FORMAT_HELP)
        return jsonify(
            {
                "ok": True,
                "request_id": row["id"],
                "status": "pending",
                "houses_detected": summary.get("count") or 0,
                "message": "Queued in OpenPorch Incoming Push Requests awaiting admin approval.",
            }
        ), 201

    @app.post("/api/ingest/<token>")
    def ingest_with_token(token):
        return handle_ingest(token)

    @app.post("/api/ingest")
    def ingest_with_header():
        return handle_ingest("")

    @app.post("/api/admin/houses/<house_id>/approve")
    @require_admin
    def admin_approve_house(house_id):
        row = house_row(house_id)
        if not row:
            return json_error("House not found.", 404)
        payload = request.get_json(silent=True) or {}
        publish = bool(payload.get("publish"))
        status = "public" if publish else "delisted"
        db().execute(
            "UPDATE houses SET status = ?, updated_at = ? WHERE id = ?",
            (status, utc_now(), house_id),
        )
        db().commit()
        return jsonify({"ok": True, "house": admin_house_payload(house_row(house_id))})

    @app.post("/api/admin/houses/<house_id>/discard")
    @require_admin
    def admin_discard_house(house_id):
        row = house_row(house_id)
        if not row:
            return json_error("House not found.", 404)
        if row["status"] != "pending":
            return json_error("Only pending houses can be discarded.")
        photos = json.loads(row["photos"] or "[]")
        db().execute("DELETE FROM houses WHERE id = ?", (house_id,))
        db().commit()
        cleanup_photos(photos)
        return jsonify({"ok": True})

    @app.post("/api/admin/houses/<house_id>/status")
    @require_admin
    def admin_set_status(house_id):
        row = house_row(house_id)
        if not row:
            return json_error("House not found.", 404)
        payload = request.get_json(silent=True) or {}
        status = as_text(payload.get("status"))
        if status not in {"public", "delisted"}:
            return json_error("Status must be public or delisted.")
        if row["status"] == "pending":
            return json_error("Approve the pending house before listing it.")
        db().execute(
            "UPDATE houses SET status = ?, updated_at = ? WHERE id = ?",
            (status, utc_now(), house_id),
        )
        db().commit()
        return jsonify({"ok": True, "house": admin_house_payload(house_row(house_id))})

    @app.post("/api/admin/houses/<house_id>/photos")
    @require_admin
    def admin_add_photos(house_id):
        row = house_row(house_id)
        if not row:
            return json_error("House not found.", 404)
        photos = json.loads(row["photos"] or "[]")
        added = []
        skipped = []
        files = request.files.getlist("photos") or request.files.getlist("file") or request.files.getlist("photo")
        for storage in files:
            data = storage.read(MAX_IMAGE_BYTES + 1)
            if len(data) > MAX_IMAGE_BYTES:
                skipped.append({"filename": storage.filename, "reason": "image too large"})
                continue
            photo = write_image_bytes(data, storage.mimetype or "")
            if photo:
                added.append(photo)
            else:
                skipped.append({"filename": storage.filename, "reason": "not an image"})
        payload = request.get_json(silent=True) or {}
        urls = []
        if request.form.get("url"):
            urls.append(request.form.get("url"))
        if payload.get("url"):
            urls.append(payload.get("url"))
        urls.extend(as_url_list(payload.get("photo_urls")))
        urls.extend(as_url_list(payload.get("urls")))
        if request.form.get("urls"):
            urls.extend(as_url_list(request.form.get("urls")))
        seen = set()
        unique_urls = []
        for url in urls:
            if url not in seen:
                seen.add(url)
                unique_urls.append(url)
        existing_urls = {
            item.get("source_url")
            for item in photos
            if isinstance(item, dict) and item.get("source_url")
        }
        for url in unique_urls:
            if url in existing_urls:
                skipped.append({"url": url, "reason": "already cached"})
                continue
            photo, reason = download_image(url)
            if photo:
                existing_urls.add(url)
                added.append(photo)
            else:
                skipped.append({"url": url, "reason": reason})
        photos = normalize_photos(photos + added)
        save_photos(house_id, photos)
        LOG.info("photos added house_id=%s added=%s skipped=%s total=%s", house_id, len(added), len(skipped), len(photos))
        return jsonify(
            {
                "ok": True,
                "house": public_house(house_row(house_id), include_private=True),
                "photos_downloaded": len(added),
                "photos_skipped": skipped,
            }
        )

    @app.put("/api/admin/houses/<house_id>/photos")
    @require_admin
    def admin_reorder_photos(house_id):
        row = house_row(house_id)
        if not row:
            return json_error("House not found.", 404)
        payload = request.get_json(silent=True) or {}
        current = {item.get("id"): item for item in json.loads(row["photos"] or "[]")}
        order = payload.get("order") or payload.get("photos") or []
        cover_id = as_text(payload.get("cover_id"))
        next_photos = []
        if order and isinstance(order[0], dict):
            for item in order:
                photo_id = item.get("id")
                if photo_id in current:
                    next_photos.append(current.pop(photo_id))
        else:
            for photo_id in order:
                if photo_id in current:
                    next_photos.append(current.pop(photo_id))
        next_photos.extend(current.values())
        next_photos = normalize_photos(next_photos, cover_id=cover_id)
        save_photos(house_id, next_photos)
        LOG.info("photos reordered house_id=%s count=%s cover=%s", house_id, len(next_photos), next_photos[0]["id"] if next_photos else "")
        return jsonify({"ok": True, "house": admin_house_payload(house_row(house_id))})

    @app.delete("/api/admin/houses/<house_id>/photos/<photo_id>")
    @require_admin
    def admin_delete_photo(house_id, photo_id):
        row = house_row(house_id)
        if not row:
            return json_error("House not found.", 404)
        photos = json.loads(row["photos"] or "[]")
        remaining = []
        removed = None
        for item in photos:
            if item.get("id") == photo_id:
                removed = item
            else:
                remaining.append(item)
        if not removed:
            return json_error("Photo not found.", 404)
        remaining = normalize_photos(remaining)
        save_photos(house_id, remaining)
        cleanup_photos([removed])
        LOG.info("photo deleted house_id=%s photo_id=%s remaining=%s", house_id, photo_id, len(remaining))
        return jsonify({"ok": True, "house": admin_house_payload(house_row(house_id))})

    @app.get("/api/admin/application-form")
    @require_admin
    def admin_get_application_form():
        schema = current_application_schema()
        db().commit()
        return jsonify({"ok": True, "schema": schema, "default_schema": default_schema()})

    @app.put("/api/admin/application-form")
    @app.post("/api/admin/application-form")
    @require_admin
    def admin_save_application_form():
        payload = request.get_json(silent=True) or {}
        if payload.get("reset"):
            schema = default_schema()
        else:
            incoming = payload.get("schema") if isinstance(payload.get("schema"), dict) else payload
            schema, error = validate_schema(incoming)
            if error:
                return json_error(error)
        save_schema(db(), schema, utc_now())
        db().commit()
        return jsonify({"ok": True, "schema": schema})

    @app.post("/api/admin/applications/export-zip")
    @require_admin
    def admin_export_applications_zip():
        payload = request.get_json(silent=True) or {}
        if payload.get("all"):
            rows = db().execute("SELECT * FROM applications ORDER BY created_at DESC").fetchall()
        else:
            ids = payload.get("ids") or []
            if not isinstance(ids, list) or not ids:
                return json_error("Select at least one application to download.")
            placeholders = ",".join("?" for _ in ids)
            rows = db().execute(
                f"SELECT * FROM applications WHERE id IN ({placeholders}) ORDER BY created_at DESC",
                [as_text(item) for item in ids],
            ).fetchall()
        if not rows:
            return json_error("No applications found to download.", 404)
        applications = [application_dict(row) for row in rows]
        brand = as_text(get_settings().get("brand_name")) or "Openporch Homes"
        blob = build_applications_zip(applications, app.config["UPLOAD_DIR"], brand_name=brand)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
        return send_file(
            io.BytesIO(blob),
            mimetype="application/zip",
            as_attachment=True,
            download_name=f"openporch-applications-{stamp}.zip",
        )

    @app.get("/api/admin/applications")
    @require_admin
    def admin_applications():
        status = as_text(request.args.get("status"))
        house_id = as_text(request.args.get("house_id"))
        sql = "SELECT * FROM applications WHERE 1=1"
        params = []
        if status:
            sql += " AND status = ?"
            params.append(status)
        if house_id:
            sql += " AND house_id = ?"
            params.append(house_id)
        sql += " ORDER BY created_at DESC"
        rows = db().execute(sql, params).fetchall()
        return jsonify({"ok": True, "applications": [application_dict(row) for row in rows]})

    @app.get("/api/admin/applications/<app_id>")
    @require_admin
    def admin_get_application(app_id):
        row = db().execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()
        if not row:
            return json_error("Application not found.", 404)
        return jsonify({"ok": True, "application": application_dict(row)})

    @app.get("/api/admin/applications/<app_id>/pdf")
    @require_admin
    def admin_application_pdf(app_id):
        row = db().execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()
        if not row:
            return json_error("Application not found.", 404)
        application = application_dict(row)
        brand = as_text(get_settings().get("brand_name")) or "Openporch Homes"
        blob = build_application_pdf(application, app.config["UPLOAD_DIR"], brand_name=brand)
        filename = f"{application.get('reference_id') or app_id}.pdf"
        return send_file(
            io.BytesIO(blob),
            mimetype="application/pdf",
            as_attachment=True,
            download_name=filename,
        )

    @app.get("/api/admin/applications/<app_id>/files/<filename>")
    @require_admin
    def admin_application_file(app_id, filename):
        row = db().execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()
        if not row:
            return json_error("Application not found.", 404)
        path = attachment_path(app.config["UPLOAD_DIR"], app_id, filename)
        if not path:
            return json_error("File not found.", 404)
        mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        return send_from_directory(path.parent, path.name, mimetype=mime, as_attachment=False)

    @app.put("/api/admin/applications/<app_id>")
    @require_admin
    def admin_update_application(app_id):
        row = db().execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()
        if not row:
            return json_error("Application not found.", 404)
        payload = request.get_json(silent=True) or {}
        status = as_text(payload.get("status")) or row["status"]
        if status not in APPLICATION_STATUSES:
            return json_error("Invalid application status.")
        notes = payload["admin_notes"] if "admin_notes" in payload else row["admin_notes"]
        db().execute(
            "UPDATE applications SET status = ?, admin_notes = ?, updated_at = ? WHERE id = ?",
            (status, as_text(notes), utc_now(), app_id),
        )
        db().commit()
        updated = db().execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()
        return jsonify({"ok": True, "application": application_dict(updated)})

    @app.delete("/api/admin/applications/<app_id>")
    @require_admin
    def admin_delete_application(app_id):
        row = db().execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()
        if not row:
            return json_error("Application not found.", 404)
        db().execute("DELETE FROM applications WHERE id = ?", (app_id,))
        db().commit()
        cleanup_application_files(app.config["UPLOAD_DIR"], app_id)
        return jsonify({"ok": True})

    @app.get("/api/admin/chat/threads")
    @require_admin
    def admin_threads():
        rows = db().execute("SELECT * FROM chat_threads ORDER BY updated_at DESC").fetchall()
        return jsonify({"ok": True, "threads": [thread_dict(row) for row in rows]})

    @app.get("/api/admin/chat/threads/<thread_id>")
    @require_admin
    def admin_thread_detail(thread_id):
        row = db().execute("SELECT * FROM chat_threads WHERE id = ?", (thread_id,)).fetchone()
        if not row:
            return json_error("Thread not found.", 404)
        db().execute("UPDATE chat_threads SET unread_admin = 0 WHERE id = ?", (thread_id,))
        db().commit()
        row = db().execute("SELECT * FROM chat_threads WHERE id = ?", (thread_id,)).fetchone()
        return jsonify({"ok": True, "thread": thread_dict(row, include_messages=True)})

    @app.post("/api/admin/chat/threads/<thread_id>/messages")
    @require_admin
    def admin_reply(thread_id):
        row = db().execute("SELECT * FROM chat_threads WHERE id = ?", (thread_id,)).fetchone()
        if not row:
            return json_error("Thread not found.", 404)
        payload = request.get_json(silent=True) or {}
        body = as_text(payload.get("message") or payload.get("body"))
        if not body:
            return json_error("Message is required.")
        now = utc_now()
        db().execute(
            "INSERT INTO chat_messages (id, thread_id, sender, body, created_at) VALUES (?, ?, 'admin', ?, ?)",
            (uuid.uuid4().hex, thread_id, body, now),
        )
        db().execute(
            "UPDATE chat_threads SET updated_at = ?, unread_admin = 0 WHERE id = ?",
            (now, thread_id),
        )
        db().commit()
        return jsonify({"ok": True}), 201

    @app.put("/api/admin/chat/threads/<thread_id>")
    @require_admin
    def admin_update_thread(thread_id):
        row = db().execute("SELECT * FROM chat_threads WHERE id = ?", (thread_id,)).fetchone()
        if not row:
            return json_error("Thread not found.", 404)
        payload = request.get_json(silent=True) or {}
        status = as_text(payload.get("status")) or row["status"]
        if status not in {"open", "resolved"}:
            return json_error("Status must be open or resolved.")
        db().execute(
            "UPDATE chat_threads SET status = ?, updated_at = ? WHERE id = ?",
            (status, utc_now(), thread_id),
        )
        db().commit()
        updated = db().execute("SELECT * FROM chat_threads WHERE id = ?", (thread_id,)).fetchone()
        return jsonify({"ok": True, "thread": thread_dict(updated, include_messages=True)})

    @app.delete("/api/admin/chat/threads/<thread_id>")
    @require_admin
    def admin_delete_thread(thread_id):
        row = db().execute("SELECT * FROM chat_threads WHERE id = ?", (thread_id,)).fetchone()
        if not row:
            return json_error("Thread not found.", 404)
        db().execute("DELETE FROM chat_messages WHERE thread_id = ?", (thread_id,))
        db().execute("DELETE FROM chat_threads WHERE id = ?", (thread_id,))
        db().commit()
        return jsonify({"ok": True})

    @app.get("/api/admin/settings")
    @require_admin
    def admin_get_settings():
        return jsonify({"ok": True, "settings": admin_settings_payload()})

    @app.put("/api/admin/settings")
    @require_admin
    def admin_put_settings():
        payload = request.get_json(silent=True) or {}
        incoming = payload.get("settings") if isinstance(payload.get("settings"), dict) else payload
        if "signup_verification_mode" in incoming:
            mode = as_text(incoming.get("signup_verification_mode")).lower()
            if mode not in {"email", "robot"}:
                return json_error("signup_verification_mode must be email or robot.")
            incoming = dict(incoming)
            incoming["signup_verification_mode"] = mode
        if "homepage_showcase_mode" in incoming:
            showcase = as_text(incoming.get("homepage_showcase_mode")).lower()
            if showcase not in {"standard", "rotate_top_viewed"}:
                return json_error("homepage_showcase_mode must be standard or rotate_top_viewed.")
            incoming = dict(incoming)
            incoming["homepage_showcase_mode"] = showcase
        if "website_theme" in incoming:
            try:
                theme = normalize_website_theme(incoming.get("website_theme"))
            except ValueError as exc:
                return json_error(str(exc))
            incoming = dict(incoming)
            incoming["website_theme"] = theme
        if "holiday_promo_banner" in incoming:
            incoming = dict(incoming)
            incoming["holiday_promo_banner"] = normalize_flag(incoming.get("holiday_promo_banner"))
        if any(key in incoming for key in AUTO_PRICE_REVIEW_KEYS):
            try:
                normalized_review = normalize_auto_price_review_settings(incoming, get_settings())
            except ValueError as exc:
                return json_error(str(exc))
            incoming = dict(incoming)
            incoming.update(normalized_review)
        for key in ADMIN_SETTING_KEYS:
            if key not in incoming:
                continue
            value = incoming[key]
            if key in NOTIFY_KEYS:
                value = "1" if setting_enabled(value) or value in {True, 1, "1", "true", "on"} else "0"
            set_setting(key, value)
        db().commit()
        return jsonify({"ok": True, "settings": admin_settings_payload()})

    @app.get("/api/admin/site-settings")
    @require_admin
    def admin_get_site_settings():
        settings = get_settings()
        return jsonify(
            {
                "ok": True,
                "settings": {
                    key: settings.get(key, DEFAULT_SETTINGS.get(key, ""))
                    for key in PERSISTED_SITE_SETTING_KEYS
                },
            }
        )

    @app.put("/api/admin/site-settings")
    @app.post("/api/admin/site-settings")
    @require_admin
    def admin_put_site_settings():
        payload = request.get_json(silent=True) or {}
        incoming = payload.get("settings") if isinstance(payload.get("settings"), dict) else payload
        updates = {}
        if "website_theme" in incoming:
            try:
                updates["website_theme"] = normalize_website_theme(incoming.get("website_theme"))
            except ValueError as exc:
                return json_error(str(exc))
        if "holiday_promo_banner" in incoming:
            updates["holiday_promo_banner"] = normalize_flag(incoming.get("holiday_promo_banner"))
        if any(key in incoming for key in AUTO_PRICE_REVIEW_KEYS):
            try:
                updates.update(normalize_auto_price_review_settings(incoming, get_settings()))
            except ValueError as exc:
                return json_error(str(exc))
        if not updates:
            return json_error("Provide website_theme, holiday_promo_banner, or auto price review settings.")
        for key, value in updates.items():
            set_setting(key, value)
        db().commit()
        settings = get_settings()
        return jsonify(
            {
                "ok": True,
                "settings": {
                    key: settings.get(key, DEFAULT_SETTINGS.get(key, ""))
                    for key in PERSISTED_SITE_SETTING_KEYS
                },
            }
        )

    @app.post("/api/admin/change-password")
    @require_admin
    def admin_change_password():
        payload = request.get_json(silent=True) or {}
        current = as_text(payload.get("current_password"))
        new_password = as_text(payload.get("new_password"))
        if len(new_password) < 8:
            return json_error("New password must be at least 8 characters.")
        if not admin_password_ok(current):
            return json_error("Current password is incorrect.", 401)
        set_setting("admin_password_hash", hash_password(new_password))
        db().commit()
        token, exp = sign_token()
        return jsonify({"ok": True, "token": token, "expires_at": exp})

    @app.post("/api/admin/test-discord")
    @require_admin
    def admin_test_discord():
        webhook = discord_webhook_url()
        if not webhook:
            return json_error("Discord webhook URL is not configured.", 400)
        payload = {
            "embeds": [
                {
                    "title": "Openporch Homes test notification",
                    "description": "Discord alerts are connected for this site.",
                    "color": 0x1D5BD6,
                    "footer": {"text": f"Openporch Homes · {wat_now()}"},
                }
            ],
            "allowed_mentions": {"parse": []},
        }
        try:
            _discord_post(webhook, payload)
        except Exception as exc:
            return json_error(f"Discord test failed: {exc}", 502)
        return jsonify({"ok": True, "success": True})

    @app.get("/api/admin/renters")
    @require_admin
    def admin_renters():
        rows = db().execute("SELECT * FROM renters ORDER BY created_at DESC").fetchall()
        return jsonify({"ok": True, "renters": [renter_public(row) for row in rows]})

    @app.post("/api/track/visit")
    def track_visit():
        payload = request.get_json(silent=True) or {}
        path = as_text(payload.get("path") or request.headers.get("X-Page-Path") or "/")
        user_agent = as_text(payload.get("user_agent") or request.headers.get("User-Agent"))
        if "admin" in path.lower() or is_bot_user_agent(user_agent):
            return jsonify({"ok": True, "skipped": True})
        renter = current_renter()
        ip = client_ip()
        now = time.time()
        row = db().execute("SELECT * FROM visit_alerts WHERE ip = ?", (ip,)).fetchone()
        newly_signed_in = bool(renter) and (not row or row["last_renter_id"] != renter["id"])
        if row and not newly_signed_in and (now - float(row["last_alert_at"] or 0)) < VISIT_RATE_SECONDS:
            return jsonify({"ok": True, "rate_limited": True})
        db().execute(
            """
            INSERT INTO visit_alerts(ip, last_alert_at, last_renter_id) VALUES (?, ?, ?)
            ON CONFLICT(ip) DO UPDATE SET last_alert_at = excluded.last_alert_at, last_renter_id = excluded.last_renter_id
            """,
            (ip, now, renter["id"] if renter else ""),
        )
        db().commit()
        fields = [
            {"name": "Page", "value": path or "/"},
            {"name": "Referrer", "value": as_text(payload.get("referrer")) or "Direct"},
            {"name": "Browser / device", "value": describe_client(user_agent)},
            {"name": "Time", "value": wat_now()},
            {"name": "Renter", "value": renter_label(renter) if renter else "Guest visitor"},
        ]
        if renter:
            fields.append({"name": "Renter email", "value": renter["email"]})
        notify_discord_async("notify_visit", "Renter visited the website", fields)
        return jsonify({"ok": True})

    @app.post("/api/track/house-view")
    def track_house_view():
        payload = request.get_json(silent=True) or {}
        house_id = as_text(payload.get("house_id"))
        house = house_row(house_id) if house_id else None
        if not house or house["status"] != "public":
            return json_error("Listing not found.", 404)
        renter = current_renter()
        fields = house_alert_fields(house)
        fields.append({"name": "Renter", "value": renter_label(renter)})
        notify_discord_async("notify_house_view", "House address viewed", fields, color=0x175CD3)
        db().execute(
            "UPDATE houses SET view_count = COALESCE(view_count, 0) + 1 WHERE id = ?",
            (house_id,),
        )
        db().commit()
        updated = house_row(house_id)
        return jsonify({"ok": True, "view_count": int(updated["view_count"] or 0)})

    @app.post("/api/track/phone-view")
    def track_phone_view():
        payload = request.get_json(silent=True) or {}
        house_id = as_text(payload.get("house_id")) or None
        house = house_row(house_id) if house_id else None
        if house_id and (not house or house["status"] != "public"):
            return json_error("Listing not found.", 404)
        renter = current_renter()
        fields = house_alert_fields(house)
        fields.append({"name": "Renter", "value": renter_label(renter)})
        notify_discord_async("notify_phone_view", "Phone number viewed", fields, color=0xB54708)
        phone = get_settings().get("phone") or DEFAULT_PHONE
        return jsonify({"ok": True, "phone": phone})

    @app.get("/api/auth/robot-challenge")
    def robot_challenge():
        challenge_id = uuid.uuid4().hex
        if secrets.randbelow(2) == 0:
            left = secrets.randbelow(8) + 2
            right = secrets.randbelow(8) + 1
            if secrets.randbelow(2) == 0:
                question = f"What is {left} + {right}?"
                answer = str(left + right)
            else:
                if right > left:
                    left, right = right, left
                question = f"What is {left} - {right}?"
                answer = str(left - right)
        else:
            word = ROBOT_WORDS[secrets.randbelow(len(ROBOT_WORDS))]
            question = f"Type the word {word}"
            answer = word
        expires_at = int(time.time()) + ROBOT_TTL_SECONDS
        db().execute(
            "INSERT INTO robot_challenges(id, answer, expires_at, used) VALUES (?, ?, ?, 0)",
            (challenge_id, answer.upper(), expires_at),
        )
        db().commit()
        return jsonify({"ok": True, "challenge_id": challenge_id, "question": question, "expires_in": 600})

    def consume_robot_challenge(challenge_id, answer):
        row = db().execute("SELECT * FROM robot_challenges WHERE id = ?", (challenge_id,)).fetchone()
        if not row:
            return False, "Robot challenge is invalid."
        if row["used"]:
            return False, "Robot challenge was already used."
        if int(row["expires_at"]) < int(time.time()):
            return False, "Robot challenge expired. Request a new one."
        given = as_text(answer).upper()
        db().execute("UPDATE robot_challenges SET used = 1 WHERE id = ?", (challenge_id,))
        db().commit()
        if not given or given != as_text(row["answer"]).upper():
            return False, "Robot challenge answer is incorrect."
        return True, None

    @app.post("/api/renter/register")
    def renter_register():
        payload = request.get_json(silent=True) or {}
        full_name = as_text(payload.get("full_name"))
        email = as_text(payload.get("email")).lower()
        password = as_text(payload.get("password"))
        phone = as_text(payload.get("phone"))
        move_in_date = as_text(payload.get("move_in_date"))
        if not full_name or not email or not password or not phone or not move_in_date:
            return json_error("Full name, email, password, phone, and desired move-in date are required.")
        if not EMAIL_RE.match(email):
            return json_error("Enter a valid email address.")
        if len(password) < 8:
            return json_error("Password must be at least 8 characters.")
        existing = db().execute("SELECT * FROM renters WHERE email = ?", (email,)).fetchone()
        if existing:
            return json_error("An account with that email already exists.", 409)
        mode = as_text(get_settings().get("signup_verification_mode") or "robot").lower()
        renter_id = uuid.uuid4().hex
        now = utc_now()
        verified = 0
        if mode == "robot":
            ok, error = consume_robot_challenge(
                as_text(payload.get("robot_challenge_id")),
                payload.get("robot_answer"),
            )
            if not ok:
                return json_error(error)
            verified = 1
        db().execute(
            """
            INSERT INTO renters (
                id, full_name, email, password_hash, phone, move_in_date, email_verified,
                verification_code, verification_sent_at, verification_attempts, verification_locked_until, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, '', '', 0, '', ?)
            """,
            (renter_id, full_name, email, hash_password(password), phone, move_in_date, verified, now),
        )
        db().commit()
        renter = db().execute("SELECT * FROM renters WHERE id = ?", (renter_id,)).fetchone()
        if mode == "email":
            sent, mail_error, _code = issue_verification_code(renter_id, email, full_name)
            response = {
                "ok": True,
                "email_verification_required": True,
                "email": email,
            }
            if not sent:
                response["mail_warning"] = mail_error
            return jsonify(response), 201
        token, exp = sign_token("renter", renter_id)
        notify_discord_async(
            "notify_signup",
            "New renter registered",
            [
                {"name": "Full name", "value": full_name},
                {"name": "Email", "value": email, "inline": True},
                {"name": "Phone", "value": phone, "inline": True},
                {"name": "Desired move-in date", "value": move_in_date, "inline": True},
            ],
            color=0x067647,
        )
        return jsonify({"ok": True, "user": renter_public(renter), "token": token, "expires_at": exp}), 201

    @app.post("/api/renter/verify-email")
    def renter_verify_email():
        payload = request.get_json(silent=True) or {}
        email = as_text(payload.get("email")).lower()
        code = as_text(payload.get("code"))
        renter = db().execute("SELECT * FROM renters WHERE email = ?", (email,)).fetchone()
        if not renter:
            return json_error("Account not found.", 404)
        locked_until = parse_iso(renter["verification_locked_until"])
        if locked_until and locked_until > datetime.now(timezone.utc):
            return json_error("Too many incorrect attempts. Try again in 15 minutes.", 429)
        sent_at = parse_iso(renter["verification_sent_at"])
        if not sent_at or datetime.now(timezone.utc) - sent_at > timedelta(seconds=EMAIL_CODE_TTL_SECONDS):
            return json_error("Verification code expired. Request a new code.")
        if code != renter["verification_code"]:
            attempts = int(renter["verification_attempts"] or 0) + 1
            locked = ""
            if attempts >= EMAIL_MAX_ATTEMPTS:
                locked = (datetime.now(timezone.utc) + timedelta(seconds=EMAIL_LOCK_SECONDS)).replace(microsecond=0).isoformat()
            db().execute(
                "UPDATE renters SET verification_attempts = ?, verification_locked_until = ? WHERE id = ?",
                (attempts, locked, renter["id"]),
            )
            db().commit()
            if locked:
                return json_error("Too many incorrect attempts. Try again in 15 minutes.", 429)
            return json_error("Invalid verification code.")
        db().execute(
            """
            UPDATE renters
            SET email_verified = 1, verification_code = '', verification_attempts = 0, verification_locked_until = ''
            WHERE id = ?
            """,
            (renter["id"],),
        )
        db().commit()
        renter = db().execute("SELECT * FROM renters WHERE id = ?", (renter["id"],)).fetchone()
        token, exp = sign_token("renter", renter["id"])
        notify_discord_async(
            "notify_signup",
            "New renter registered",
            [
                {"name": "Full name", "value": renter["full_name"]},
                {"name": "Email", "value": renter["email"], "inline": True},
                {"name": "Phone", "value": renter["phone"], "inline": True},
                {"name": "Desired move-in date", "value": renter["move_in_date"], "inline": True},
            ],
            color=0x067647,
        )
        return jsonify({"ok": True, "user": renter_public(renter), "token": token, "expires_at": exp})

    @app.post("/api/renter/resend-verification")
    def renter_resend_verification():
        payload = request.get_json(silent=True) or {}
        email = as_text(payload.get("email")).lower()
        renter = db().execute("SELECT * FROM renters WHERE email = ?", (email,)).fetchone()
        if not renter:
            return json_error("Account not found.", 404)
        if renter["email_verified"]:
            return json_error("This account is already verified.")
        sent_at = parse_iso(renter["verification_sent_at"])
        if sent_at:
            elapsed = (datetime.now(timezone.utc) - sent_at).total_seconds()
            if elapsed < EMAIL_RESEND_COOLDOWN:
                wait = int(EMAIL_RESEND_COOLDOWN - elapsed)
                return json_error(f"Please wait {wait} seconds before requesting another code.", 429)
        sent, mail_error, _code = issue_verification_code(renter["id"], renter["email"], renter["full_name"])
        response = {"ok": True, "email": email}
        if not sent:
            response["mail_warning"] = mail_error
        return jsonify(response)

    @app.post("/api/renter/login")
    def renter_login():
        payload = request.get_json(silent=True) or {}
        email = as_text(payload.get("email")).lower()
        password = as_text(payload.get("password"))
        renter = db().execute("SELECT * FROM renters WHERE email = ?", (email,)).fetchone()
        if not renter or not verify_password_hash(password, renter["password_hash"]):
            return json_error("Invalid email or password.", 401)
        mode = as_text(get_settings().get("signup_verification_mode") or "robot").lower()
        if mode == "email" and not renter["email_verified"]:
            return jsonify({"ok": False, "error": "Verify your email to sign in.", "needs_verification": True, "email": email}), 403
        token, exp = sign_token("renter", renter["id"])
        return jsonify({"ok": True, "user": renter_public(renter), "token": token, "expires_at": exp})

    @app.get("/api/renter/me")
    def renter_me():
        renter = current_renter()
        if not renter:
            return json_error("Authentication required.", 401)
        return jsonify({"ok": True, "user": renter_public(renter)})

    def require_saver(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not current_saver_id():
                return json_error("Sign in to save houses.", 401)
            return fn(*args, **kwargs)

        return wrapper

    def public_house_or_404(house_id):
        row = house_row(house_id)
        if not row or row["status"] != "public":
            return None
        return public_house(row)

    def request_origin():
        proto = request.headers.get("X-Forwarded-Proto") or request.scheme or "https"
        host = request.headers.get("X-Forwarded-Host") or request.host
        return f"{proto}://{host}".rstrip("/")

    def absolute_media_url(path):
        text = as_text(path)
        if not text:
            return ""
        if text.startswith("https://") or text.startswith("http://"):
            parsed = urlparse(text)
            if is_local_upload_url(parsed.path):
                return request_origin() + parsed.path
            return ""
        if not text.startswith("/"):
            text = "/" + text
        if not is_local_upload_url(text):
            return ""
        return request_origin() + text

    def clean_public_site_url(value):
        candidate = as_text(value).split("#", 1)[0]
        parsed = urlparse(candidate)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return "https://openporch.homes/"
        path = parsed.path or "/"
        lowered = path.lower()
        if lowered.endswith("/index.html"):
            path = path[: -len("index.html")]
        elif lowered.endswith("index.html"):
            path = path[: -len("index.html")]
        elif lowered.endswith("/admin.html"):
            path = path[: -len("admin.html")] + "admin/"
        elif lowered.endswith(".html"):
            path = path[: -5]
        if not path:
            path = "/"
        cleaned = parsed._replace(path=path, fragment="").geturl()
        return cleaned

    def public_site_url(override=""):
        candidate = as_text(override) or app.config.get("PUBLIC_SITE_URL") or ""
        parsed = urlparse(candidate)
        if parsed.scheme in {"http", "https"} and parsed.netloc:
            return clean_public_site_url(candidate)
        return "https://openporch.homes/"

    def house_share_copy(house):
        title = house.get("title") or house.get("address") or "Florida or California rental"
        rent = house.get("rent_price")
        rent_text = f"${int(rent):,}/mo" if rent is not None else "Rent on request"
        def count_label(value, suffix):
            if value is None or value == "":
                return "– " + suffix
            number = float(value)
            shown = str(int(number)) if number.is_integer() else str(number)
            return shown + " " + suffix

        bits = [
            rent_text,
            count_label(house.get("beds"), "bd"),
            count_label(house.get("baths"), "ba"),
        ]
        if house.get("sqft"):
            bits.append(f"{int(house['sqft'])} sqft")
        place = ", ".join(part for part in [house.get("city"), house.get("state"), house.get("neighborhood")] if part)
        if place:
            bits.append(place)
        description = " · ".join(bits)
        address = ", ".join(part for part in [house.get("address"), house.get("city"), house.get("state"), house.get("zip_code")] if part)
        return title, description, address

    def saved_house_rows(owner_id):
        rows = db().execute(
            """
            SELECT houses.* FROM saved_houses
            JOIN houses ON houses.id = saved_houses.house_id
            WHERE saved_houses.user_id = ? AND houses.status = 'public'
            ORDER BY saved_houses.created_at DESC
            """,
            (owner_id,),
        ).fetchall()
        return [public_house(row) for row in rows]

    @app.post("/api/users/signup")
    def user_signup():
        payload = request.get_json(silent=True) or {}
        email = as_text(payload.get("email")).lower()
        password = as_text(payload.get("password"))
        if not email or not password:
            return json_error("Email and password are required.")
        if not EMAIL_RE.match(email):
            return json_error("Enter a valid email address.")
        if len(password) < 8:
            return json_error("Password must be at least 8 characters.")
        existing = db().execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        if existing:
            return json_error("An account with that email already exists.", 409)
        user_id = uuid.uuid4().hex
        db().execute(
            "INSERT INTO users (id, email, password_hash, created_at) VALUES (?, ?, ?, ?)",
            (user_id, email, generate_password_hash(password), utc_now()),
        )
        db().commit()
        user = db().execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        token, exp = sign_token("user", user_id)
        LOG.info("user signup user_id=%s", user_id)
        return jsonify({"ok": True, "user": user_public(user), "token": token, "expires_at": exp}), 201

    @app.post("/api/users/login")
    def user_login():
        payload = request.get_json(silent=True) or {}
        email = as_text(payload.get("email")).lower()
        password = as_text(payload.get("password"))
        user = db().execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if not user or not check_password_hash(user["password_hash"], password):
            return json_error("Invalid email or password.", 401)
        token, exp = sign_token("user", user["id"])
        return jsonify({"ok": True, "user": user_public(user), "token": token, "expires_at": exp})

    @app.post("/api/users/logout")
    def user_logout():
        token = bearer_token()
        parsed = parse_token(token) if token else None
        if token and parsed:
            exp = int(time.time()) + TOKEN_TTL_SECONDS
            db().execute(
                "INSERT OR REPLACE INTO revoked_tokens(token_hash, expires_at) VALUES (?, ?)",
                (hashlib.sha256(token.encode("utf-8")).hexdigest(), exp),
            )
            db().commit()
        return jsonify({"ok": True})

    @app.get("/api/users/me")
    def user_me():
        user = current_user()
        if user:
            return jsonify({"ok": True, "user": user_public(user), "kind": "user"})
        renter = current_renter()
        if renter:
            return jsonify({"ok": True, "user": renter_public(renter), "kind": "renter"})
        return json_error("Authentication required.", 401)

    @app.get("/api/users/saved-houses")
    @require_saver
    def list_saved_houses():
        houses = list_houses_payload(saved_house_rows(current_saver_id()))
        return jsonify({"ok": True, "houses": houses, "ids": [house["id"] for house in houses], "count": len(houses)})

    @app.post("/api/users/saved-houses")
    @require_saver
    def add_saved_house():
        payload = request.get_json(silent=True) or {}
        house_id = as_text(payload.get("house_id"))
        house = public_house_or_404(house_id)
        if not house:
            return json_error("Listing not found.", 404)
        db().execute(
            "INSERT OR IGNORE INTO saved_houses(user_id, house_id, created_at) VALUES (?, ?, ?)",
            (current_saver_id(), house_id, utc_now()),
        )
        db().commit()
        houses = saved_house_rows(current_saver_id())
        return jsonify({"ok": True, "saved": True, "house": house, "ids": [item["id"] for item in houses]}), 201

    @app.delete("/api/users/saved-houses/<house_id>")
    @require_saver
    def remove_saved_house(house_id):
        db().execute(
            "DELETE FROM saved_houses WHERE user_id = ? AND house_id = ?",
            (current_saver_id(), house_id),
        )
        db().commit()
        houses = saved_house_rows(current_saver_id())
        return jsonify({"ok": True, "saved": False, "ids": [item["id"] for item in houses]})

    DISCOVERY_BOTS = (
        "*",
        "Googlebot",
        "Bingbot",
        "OAI-SearchBot",
        "GPTBot",
        "ChatGPT-User",
        "PerplexityBot",
        "ClaudeBot",
        "Claude-SearchBot",
        "anthropic-ai",
        "Google-Extended",
        "Applebot-Extended",
    )

    def sitemap_lastmod(value):
        text = as_text(value)
        if len(text) >= 10 and text[4] == "-" and text[7] == "-":
            return text[:10]
        return datetime.now(timezone.utc).date().isoformat()

    def published_houses():
        rows = db().execute(
            "SELECT * FROM houses WHERE status = 'public' ORDER BY updated_at DESC"
        ).fetchall()
        return [public_house(row) for row in rows]

    def listing_schema_type(property_type):
        kind = as_text(property_type).strip().lower()
        if kind == "house":
            return "SingleFamilyResidence"
        if kind in {"apartment", "studio"}:
            return "Apartment"
        return "Residence"

    def listing_json_ld(house, share_url, image_url):
        title, description, _address = house_share_copy(house)
        residence = {
            "@type": listing_schema_type(house.get("property_type")),
            "name": title,
            "description": description,
            "url": share_url,
            "address": {
                "@type": "PostalAddress",
                "streetAddress": house.get("address") or "",
                "addressLocality": house.get("city") or "",
                "addressRegion": house.get("state") or resolve_house_state("", house.get("address"), house.get("city"), zip_code=house.get("zip_code")),
                "postalCode": house.get("zip_code") or "",
                "addressCountry": "US",
            },
        }
        if image_url:
            residence["image"] = image_url
        if house.get("beds") is not None:
            residence["numberOfBedrooms"] = house.get("beds")
        if house.get("baths") is not None:
            residence["numberOfBathroomsTotal"] = house.get("baths")
        if house.get("sqft"):
            residence["floorSize"] = {
                "@type": "QuantitativeValue",
                "value": house.get("sqft"),
                "unitCode": "FTK",
            }
        if house.get("rent_price") is not None:
            rent = house.get("rent_price")
            residence["offers"] = {
                "@type": "Offer",
                "price": rent,
                "priceCurrency": "USD",
                "availability": "https://schema.org/InStock",
                "url": share_url,
                "priceSpecification": {
                    "@type": "UnitPriceSpecification",
                    "price": rent,
                    "priceCurrency": "USD",
                    "unitText": "MONTH",
                },
            }
        payload = {"@context": "https://schema.org", **residence}
        return json.dumps(payload, ensure_ascii=True).replace("<", "\\u003c")

    def discovery_robots_txt():
        origin = request_origin()
        lines = []
        for agent in DISCOVERY_BOTS:
            lines.extend(
                [
                    f"User-agent: {agent}",
                    "Allow: /",
                    "Allow: /share/",
                    "Allow: /sitemap.xml",
                    "Allow: /llms.txt",
                    "Disallow: /api/admin/",
                    "",
                ]
            )
        lines.append(f"Sitemap: {origin}/sitemap.xml")
        lines.append("")
        return "\n".join(lines)

    def discovery_sitemap_xml():
        site = public_site_url()
        houses = published_houses()
        latest = sitemap_lastmod(houses[0].get("updated_at") if houses else "")
        parts = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
            "  <url>",
            f"    <loc>{xml_escape(site)}</loc>",
            f"    <lastmod>{xml_escape(latest)}</lastmod>",
            "    <changefreq>daily</changefreq>",
            "    <priority>1.0</priority>",
            "  </url>",
        ]
        origin = request_origin()
        for house in houses:
            loc = f"{origin}/share/{quote(house['id'])}"
            parts.extend(
                [
                    "  <url>",
                    f"    <loc>{xml_escape(loc)}</loc>",
                    f"    <lastmod>{xml_escape(sitemap_lastmod(house.get('updated_at')))}</lastmod>",
                    "    <changefreq>daily</changefreq>",
                    "    <priority>0.8</priority>",
                    "  </url>",
                ]
            )
        parts.append("</urlset>")
        parts.append("")
        return "\n".join(parts)

    def discovery_llms_txt():
        site = public_site_url()
        origin = request_origin()
        houses = published_houses()
        settings = get_settings()
        email = settings.get("email") or DEFAULT_SETTINGS["email"]
        phone = settings.get("phone") or DEFAULT_PHONE
        office = settings.get("office_address") or DEFAULT_OFFICE_ADDRESS
        hours = settings.get("hours") or DEFAULT_SETTINGS["hours"]
        areas = []
        catalog = load_site_design()
        for area in catalog.get("areas") or []:
            count = sum(1 for house in houses if house.get("area") == area.get("id"))
            if count:
                areas.append(f"{area.get('name')}: {count}")
        lines = [
            "# Openporch Homes",
            "",
            "> Openporch Homes lists Florida and California residential house and home rentals at the Owner's Listed Rent Price, the rent agreed directly with the property owner.",
            "",
            f"Base URL: {site}",
            "",
            "Openporch Homes helps renters find houses and homes across Florida and California, including Miami, Orlando, Tampa, Jacksonville, Fort Lauderdale, West Palm Beach, Naples, Sarasota, Los Angeles, San Diego, the San Francisco Bay Area, Sacramento, Fresno, San Jose, Orange County, the Inland Empire, and surrounding communities.",
            "",
            "The Owner's Listed Rent Price is the monthly rent negotiated with the property owner and listed with no hidden markup. Compare Rent shows how that price sits beside prices on other major rental websites.",
            "",
            f"Currently published Florida and California rental homes: {len(houses)}.",
        ]
        if areas:
            lines.append("Homes by Florida and California area: " + "; ".join(areas) + ".")
        lines.extend(
            [
                "",
                "## Pages",
                "",
                f"- [Florida and California house rentals]({site}): Search available homes, compare rent, save favorites, and apply online",
                f"- [Available listings]({origin}/api/houses): Current public Florida and California rental homes",
                f"- [Contact]({site}#contact): Office details and a way to chat with an agent",
                "",
            ]
        )
        if houses:
            lines.extend(["## Available homes", ""])
            for house in houses:
                title, description, _address = house_share_copy(house)
                share = f"{origin}/share/{quote(house['id'])}"
                lines.append(f"- [{title}]({share}): {description}")
            lines.append("")
        lines.extend(
            [
                "## Contact",
                "",
                f"- Email: {email}",
                f"- Phone: {phone}",
                f"- Office: {office}",
                f"- Hours: {hours}",
                "",
            ]
        )
        return "\n".join(lines)

    @app.get("/robots.txt")
    def robots_txt():
        return Response(discovery_robots_txt(), mimetype="text/plain")

    @app.get("/sitemap.xml")
    def sitemap_xml():
        return Response(discovery_sitemap_xml(), mimetype="application/xml")

    @app.get("/llms.txt")
    def llms_txt():
        return Response(discovery_llms_txt(), content_type="text/markdown; charset=utf-8")

    @app.get("/share/<house_id>")
    def share_listing(house_id):
        house = public_house_or_404(house_id)
        if not house:
            return Response("Listing not found.", status=404, mimetype="text/plain")
        title, description, address = house_share_copy(house)
        photos = house.get("photos") or []
        image_path = ""
        if photos:
            image_path = photos[0].get("url") or ""
        elif house.get("cover_url"):
            image_path = house.get("cover_url")
        image_url = absolute_media_url(image_path)
        share_url = request_origin() + f"/share/{quote(house_id)}"
        site = public_site_url(request.args.get("site"))
        listing_base = site.split("?", 1)[0]
        if listing_base.lower().endswith(".html"):
            listing_base = clean_public_site_url(listing_base)
        joiner = "&" if "?" in site else "?"
        if listing_base.endswith("/"):
            listing_url = listing_base + "?house=" + quote(house_id)
        else:
            listing_url = listing_base.rstrip("/") + "/?house=" + quote(house_id)
        if "?" in site and "house=" not in site:
            listing_url = site + joiner + "house=" + quote(house_id)
        listing_url = listing_url.replace("index.html", "").replace(".html", "")
        safe_title = html_escape(title)
        safe_description = html_escape(description)
        safe_address = html_escape(address)
        safe_image = html_escape(image_url)
        safe_share = html_escape(share_url)
        safe_listing = html_escape(listing_url)
        json_ld = listing_json_ld(house, share_url, image_url)
        image_tags = ""
        if image_url:
            image_tags = (
                f'<meta property="og:image" content="{safe_image}">\n'
                f'<meta name="twitter:image" content="{safe_image}">\n'
            )
        image_html = (
            f'<img src="{safe_image}" alt="{safe_title}">'
            if image_url
            else "<p>No listing photo yet.</p>"
        )
        html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{safe_title} · Openporch Homes</title>
  <meta name="description" content="{safe_description}">
  <meta name="robots" content="index, follow, max-image-preview:large, max-snippet:-1, max-video-preview:-1">
  <meta property="og:type" content="website">
  <meta property="og:title" content="{safe_title}">
  <meta property="og:description" content="{safe_description}">
  {image_tags}<meta property="og:url" content="{safe_share}">
  <meta property="og:site_name" content="Openporch Homes">
  <meta name="twitter:card" content="summary_large_image">
  <meta name="twitter:title" content="{safe_title}">
  <meta name="twitter:description" content="{safe_description}">
  <link rel="canonical" href="{safe_share}">
  <script type="application/ld+json">{json_ld}</script>
  <link rel="icon" href="/logo.svg" type="image/svg+xml">
  <link rel="icon" href="/favicon-32.png" type="image/png" sizes="32x32">
  <link rel="apple-touch-icon" href="/apple-touch-icon.png">
  <style>
    body {{ margin: 0; font-family: "Source Sans 3", system-ui, sans-serif; background: #F6EFE4; color: #2C211C; }}
    main {{ max-width: 720px; margin: 0 auto; padding: 24px; }}
    img {{ width: 100%; border-radius: 16px; background: #efe3d2; }}
    a {{ color: #9E3F2C; font-weight: 700; }}
  </style>
  <script>
    window.location.replace({json.dumps(listing_url)});
  </script>
</head>
<body>
  <main>
    <p>Openporch Homes</p>
    <h1>{safe_title}</h1>
    <p>{safe_address}</p>
    <p>{safe_description}</p>
    {image_html}
    <p><a href="{safe_listing}">View this listing</a></p>
  </main>
</body>
</html>
"""
        LOG.info("share page house_id=%s image=%s", house_id, bool(image_url))
        return Response(html, mimetype="text/html; charset=utf-8")

    with app.app_context():
        start_image_cache_worker()
        pending_jobs = db().execute(
            "SELECT COUNT(*) AS n FROM image_cache_jobs WHERE status IN ('pending', 'running')"
        ).fetchone()
        if pending_jobs and pending_jobs["n"]:
            image_cache_wakeup.set()

    return app


app = create_app()


if __name__ == "__main__":
    port = int(os.environ.get("PORT") or "5010")
    app.run(host="0.0.0.0", port=port, debug=os.environ.get("FLASK_DEBUG") == "1")
