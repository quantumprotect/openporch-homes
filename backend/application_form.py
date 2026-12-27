"""Rental application form schema, submissions, PDF, and ZIP export."""
from __future__ import annotations

import io
import json
import re
import uuid
import zipfile
from copy import deepcopy
from pathlib import Path

FIELD_TYPES = (
    "short_text",
    "long_text",
    "number",
    "date",
    "yes_no",
    "dropdown",
    "single_select",
    "multi_select",
    "file_upload",
    "checkbox",
)
OPTION_TYPES = {"dropdown", "single_select", "multi_select"}
ACCEPT_GROUPS = {
    "image": {".jpg", ".jpeg", ".png", ".webp", ".gif"},
    "pdf": {".pdf"},
    "document": {".pdf", ".doc", ".docx", ".txt", ".rtf", ".odt"},
}
DEFAULT_ACCEPT = ["image", "pdf", "document"]
MAX_FIELDS = 80
MAX_OPTIONS = 40
MAX_LABEL = 240
MAX_HELP = 500
MAX_TEXT = 4000
MAX_FILES_PER_FIELD = 10
MAX_FILE_BYTES = 8 * 1024 * 1024
FIELD_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SAFE_STORED_NAME = re.compile(r"^[A-Za-z0-9._-]+$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

NAME_HINTS = ("full_name", "name", "applicant_name", "applicant")
FIRST_NAME_HINTS = ("first_name", "given_name", "firstname")
LAST_NAME_HINTS = ("last_name", "family_name", "surname", "lastname")
EMAIL_HINTS = ("email", "email_address", "e_mail")
PHONE_HINTS = ("phone", "phone_number", "mobile", "telephone")
LEGACY_DEFAULT_FIELD_IDS = (
    "full_name",
    "email",
    "phone",
    "house_id",
    "move_in_date",
    "lease_term",
    "occupants",
    "pets_details",
    "employment",
    "monthly_income",
    "current_address",
    "notes",
)
LEGACY_DEFAULT_LABELS = (
    "Full name",
    "Email",
    "Phone",
    "Home",
    "Desired move-in date",
    "Lease term",
    "Occupants",
    "Pets",
    "Employment",
    "Monthly income",
    "Current city / address",
    "Additional notes",
)


def _field(
    field_id,
    field_type,
    label,
    *,
    required=False,
    placeholder="",
    help_text="",
    options=None,
    multiple=False,
    accept=None,
    options_source="",
    maps_to="",
    min_value=None,
    section="",
    default="",
):
    item = {
        "id": field_id,
        "type": field_type,
        "label": label,
        "required": bool(required),
        "placeholder": placeholder,
        "help_text": help_text,
        "options": list(options or []),
        "multiple": bool(multiple),
        "accept": list(accept or (DEFAULT_ACCEPT if field_type == "file_upload" else [])),
        "options_source": options_source,
        "maps_to": maps_to or field_id,
        "section": section,
        "default": default,
    }
    if min_value is not None:
        item["min"] = min_value
    return item


DEFAULT_APPLICATION_FORM = {
    "title": "Rental application",
    "intro": (
        "Complete each section so we can review your application. "
        "We never ask for a Social Security number, government ID, bank account, or payment details on this form."
    ),
    "fields": [
        _field("first_name", "short_text", "First Name", required=True, maps_to="first_name", section="Applicant Information"),
        _field("last_name", "short_text", "Last Name", required=True, maps_to="last_name", section="Applicant Information"),
        _field(
            "email",
            "short_text",
            "Email",
            required=True,
            placeholder="you@example.com",
            maps_to="email",
            section="Applicant Information",
        ),
        _field("phone", "short_text", "Phone", required=True, maps_to="phone", section="Applicant Information"),
        _field("dob", "date", "Date of Birth", maps_to="dob", section="Applicant Information"),
        _field(
            "current_street",
            "short_text",
            "Current Street Address",
            required=True,
            maps_to="current_street",
            section="Applicant Information",
        ),
        _field("current_city", "short_text", "Current City", required=True, maps_to="current_city", section="Applicant Information"),
        _field("current_state", "short_text", "Current State", required=True, maps_to="current_state", section="Applicant Information"),
        _field("current_zip", "short_text", "Current ZIP Code", required=True, maps_to="current_zip", section="Applicant Information"),
        _field(
            "house_id",
            "dropdown",
            "Home",
            placeholder="Select a home",
            help_text="Choose the listing you want to apply for.",
            options_source="houses",
            maps_to="house_id",
            section="Lease Preferences",
        ),
        _field(
            "lease_term",
            "dropdown",
            "Preferred Lease Term",
            required=True,
            options=["12 Months", "6 Months", "Month-to-Month"],
            maps_to="lease_term",
            section="Lease Preferences",
            default="12 Months",
        ),
        _field(
            "move_in_date",
            "date",
            "Desired Move-in Date",
            required=True,
            maps_to="move_in_date",
            section="Lease Preferences",
        ),
        _field("employer", "short_text", "Current Employer", maps_to="employment", section="Employment & Income"),
        _field(
            "monthly_income",
            "short_text",
            "Monthly Income (USD)",
            placeholder="$0.00",
            maps_to="monthly_income",
            section="Employment & Income",
        ),
        _field("employed_since", "date", "Employed Since", maps_to="employed_since", section="Employment & Income"),
        _field(
            "prev_landlord",
            "short_text",
            "Previous Landlord Name & Phone",
            maps_to="prev_landlord",
            section="Rental History",
        ),
        _field("prev_address", "short_text", "Previous Address", maps_to="prev_address", section="Rental History"),
        _field("leaving_reason", "long_text", "Reason for Leaving", maps_to="leaving_reason", section="Rental History"),
        _field(
            "other_occupants",
            "long_text",
            "Other Occupants",
            placeholder="Name - Age - Relationship",
            maps_to="other_occupants",
            section="Household & Pets",
        ),
        _field(
            "pets",
            "long_text",
            "Pets",
            placeholder="Type, breed, weight, and number of pets (or None)",
            maps_to="pets_details",
            section="Household & Pets",
        ),
        _field(
            "emergency_first",
            "short_text",
            "Emergency Contact First Name",
            maps_to="emergency_first",
            section="Emergency Contact & Personal Reference",
        ),
        _field(
            "emergency_last",
            "short_text",
            "Emergency Contact Last Name",
            maps_to="emergency_last",
            section="Emergency Contact & Personal Reference",
        ),
        _field(
            "emergency_phone",
            "short_text",
            "Emergency Contact Phone",
            maps_to="emergency_phone",
            section="Emergency Contact & Personal Reference",
        ),
        _field(
            "reference_name",
            "short_text",
            "Personal Reference Name",
            maps_to="reference_name",
            section="Emergency Contact & Personal Reference",
        ),
        _field(
            "reference_phone",
            "short_text",
            "Personal Reference Phone",
            maps_to="reference_phone",
            section="Emergency Contact & Personal Reference",
        ),
        _field(
            "eviction",
            "yes_no",
            "Prior Eviction",
            maps_to="eviction",
            section="Background Questions",
            default="no",
        ),
        _field(
            "bankruptcy",
            "yes_no",
            "Prior Bankruptcy",
            maps_to="bankruptcy",
            section="Background Questions",
            default="no",
        ),
        _field(
            "felony",
            "yes_no",
            "Prior Felony",
            maps_to="felony",
            section="Background Questions",
            default="no",
        ),
        _field(
            "collections",
            "yes_no",
            "Accounts in Collections",
            maps_to="collections",
            section="Background Questions",
            default="no",
        ),
        _field(
            "background_explain",
            "long_text",
            "Background Explanation",
            placeholder="If you answered Yes to any question above, briefly explain...",
            maps_to="background_explain",
            section="Background Questions",
        ),
        _field(
            "terms_accepted",
            "checkbox",
            "I accept the Terms and Conditions",
            required=True,
            maps_to="terms_accepted",
            section="Terms & Confirmation",
        ),
    ],
}


def default_schema():
    return deepcopy(DEFAULT_APPLICATION_FORM)


def as_text(value):
    if value is None:
        return ""
    if isinstance(value, (list, dict)):
        return json.dumps(value)
    return str(value).strip()


def as_bool(value):
    if isinstance(value, bool):
        return value
    text = as_text(value).lower()
    return text in {"1", "true", "yes", "on"}


def slug_id(label, existing):
    base = re.sub(r"[^A-Za-z0-9]+", "_", as_text(label).lower()).strip("_") or "field"
    if not base[0].isalpha():
        base = "field_" + base
    candidate = base[:64]
    index = 2
    while candidate in existing:
        suffix = f"_{index}"
        candidate = (base[: 64 - len(suffix)] + suffix)
        index += 1
    return candidate


def sanitize_filename(name):
    raw = Path(as_text(name) or "file").name
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("._") or "file"
    if cleaned in {".", ".."}:
        cleaned = "file"
    return cleaned[:80]


def safe_folder_name(value, fallback="applicant"):
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", as_text(value) or fallback).strip("._") or fallback
    return cleaned[:48]


def parse_json_value(raw, default):
    if raw in (None, ""):
        return deepcopy(default)
    if isinstance(raw, (dict, list)):
        return raw
    try:
        parsed = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return deepcopy(default)
    return parsed


def validate_schema(payload):
    if not isinstance(payload, dict):
        return None, "Form schema must be an object."
    title = as_text(payload.get("title")) or "Rental application"
    intro = as_text(payload.get("intro"))
    fields = payload.get("fields")
    if not isinstance(fields, list) or not fields:
        return None, "Add at least one form field."
    if len(fields) > MAX_FIELDS:
        return None, f"A form can have at most {MAX_FIELDS} fields."
    cleaned = []
    seen = set()
    for index, raw in enumerate(fields, start=1):
        if not isinstance(raw, dict):
            return None, f"Field {index} is invalid."
        field_type = as_text(raw.get("type"))
        if field_type not in FIELD_TYPES:
            return None, f"Field {index} has an unsupported type."
        label = as_text(raw.get("label"))
        if not label:
            return None, f"Field {index} needs a label."
        if len(label) > MAX_LABEL:
            return None, f"Field {index} label is too long."
        field_id = as_text(raw.get("id")) or slug_id(label, seen)
        if not FIELD_ID_RE.match(field_id):
            return None, f"Field {index} has an invalid id."
        if field_id in seen:
            return None, "Each field needs a unique id."
        seen.add(field_id)
        placeholder = as_text(raw.get("placeholder"))[:MAX_LABEL]
        help_text = as_text(raw.get("help_text") or raw.get("help"))[:MAX_HELP]
        options_source = as_text(raw.get("options_source"))
        if options_source and options_source != "houses":
            return None, f"{label} has an unsupported options source."
        options = []
        if field_type in OPTION_TYPES and options_source != "houses":
            raw_options = raw.get("options") or []
            if isinstance(raw_options, str):
                raw_options = [part.strip() for part in re.split(r"[\n,]", raw_options) if part.strip()]
            if not isinstance(raw_options, list) or not raw_options:
                return None, f"{label} needs at least one option."
            if len(raw_options) > MAX_OPTIONS:
                return None, f"{label} has too many options."
            for option in raw_options:
                text = as_text(option)
                if not text:
                    return None, f"{label} has an empty option."
                if text not in options:
                    options.append(text[:MAX_LABEL])
        accept = []
        multiple = False
        if field_type == "file_upload":
            multiple = as_bool(raw.get("multiple"))
            raw_accept = raw.get("accept") or DEFAULT_ACCEPT
            if isinstance(raw_accept, str):
                raw_accept = [part.strip() for part in raw_accept.split(",") if part.strip()]
            if not isinstance(raw_accept, list) or not raw_accept:
                raw_accept = list(DEFAULT_ACCEPT)
            for item in raw_accept:
                key = as_text(item).lower()
                if key in ACCEPT_GROUPS and key not in accept:
                    accept.append(key)
            if not accept:
                return None, f"{label} needs at least one accepted file type."
        item = {
            "id": field_id,
            "type": field_type,
            "label": label,
            "required": as_bool(raw.get("required")),
            "placeholder": placeholder,
            "help_text": help_text,
            "options": options,
            "multiple": multiple,
            "accept": accept,
            "options_source": options_source,
            "maps_to": as_text(raw.get("maps_to")) or field_id,
            "section": as_text(raw.get("section"))[:MAX_LABEL],
            "default": as_text(raw.get("default"))[:MAX_LABEL],
        }
        if field_type == "number" and raw.get("min") not in (None, ""):
            try:
                item["min"] = float(raw.get("min"))
                if item["min"].is_integer():
                    item["min"] = int(item["min"])
            except (TypeError, ValueError):
                return None, f"{label} has an invalid minimum."
        cleaned.append(item)
    return {"title": title[:MAX_LABEL], "intro": intro[:MAX_HELP], "fields": cleaned}, None


def load_schema_row(conn):
    row = conn.execute("SELECT schema_json FROM application_form_schema WHERE id = 1").fetchone()
    if not row:
        return None
    parsed = parse_json_value(row[0] if not hasattr(row, "keys") else row["schema_json"], None)
    schema, error = validate_schema(parsed) if parsed else (None, "invalid")
    return schema if schema and not error else None


def save_schema(conn, schema, now):
    conn.execute(
        """
        INSERT INTO application_form_schema (id, schema_json, updated_at)
        VALUES (1, ?, ?)
        ON CONFLICT(id) DO UPDATE SET schema_json = excluded.schema_json, updated_at = excluded.updated_at
        """,
        (json.dumps(schema), now),
    )


def is_legacy_untouched_default(schema):
    fields = schema.get("fields") or []
    ids = tuple(field.get("id") for field in fields)
    labels = tuple(field.get("label") for field in fields)
    return ids == LEGACY_DEFAULT_FIELD_IDS and labels == LEGACY_DEFAULT_LABELS


def ensure_schema(conn, now):
    schema = load_schema_row(conn)
    if schema:
        if is_legacy_untouched_default(schema):
            schema = default_schema()
            save_schema(conn, schema, now)
        return schema
    schema = default_schema()
    save_schema(conn, schema, now)
    return schema


def field_map(schema):
    return {field["id"]: field for field in schema.get("fields") or []}


def allowed_extensions(field):
    allowed = set()
    for group in field.get("accept") or DEFAULT_ACCEPT:
        allowed.update(ACCEPT_GROUPS.get(group, set()))
    return allowed


def sniff_kind(data, filename):
    name = (filename or "").lower()
    ext = Path(name).suffix
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg", "image"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png", "image"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return "image/gif", ".gif", "image"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", ".webp", "image"
    if data.startswith(b"%PDF-"):
        return "application/pdf", ".pdf", "pdf"
    if ext in {".txt"} or (data and b"\x00" not in data[:1024] and ext == ".txt"):
        return "text/plain", ".txt", "document"
    if ext in {".doc"} and data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return "application/msword", ".doc", "document"
    if ext in {".docx", ".odt"} and data[:2] == b"PK":
        mime = (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            if ext == ".docx"
            else "application/vnd.oasis.opendocument.text"
        )
        return mime, ext, "document"
    if ext == ".rtf" and data.lstrip().startswith(b"{\\rtf"):
        return "application/rtf", ".rtf", "document"
    return None, ext, None


def collect_uploads(files, field):
    field_id = field["id"]
    collected = []
    if files is None:
        return collected
    keys = [field_id, f"file__{field_id}", f"files__{field_id}"]
    seen = set()
    for key in keys:
        if hasattr(files, "getlist"):
            items = files.getlist(key)
        else:
            item = files.get(key) if isinstance(files, dict) else None
            items = item if isinstance(item, list) else ([item] if item else [])
        for item in items:
            if not item or not getattr(item, "filename", None):
                continue
            marker = id(item)
            if marker in seen:
                continue
            seen.add(marker)
            collected.append(item)
    return collected


def save_field_files(upload_root, app_id, field, uploads):
    if not uploads:
        if field.get("required"):
            return None, f"{field['label']} is required."
        return [], None
    if not field.get("multiple") and len(uploads) > 1:
        return None, f"{field['label']} accepts one file."
    if len(uploads) > MAX_FILES_PER_FIELD:
        return None, f"{field['label']} accepts at most {MAX_FILES_PER_FIELD} files."
    allowed = allowed_extensions(field)
    dest_dir = Path(upload_root) / "applications" / app_id
    dest_dir.mkdir(parents=True, exist_ok=True)
    saved = []
    for upload in uploads:
        original = sanitize_filename(upload.filename)
        data = upload.read(MAX_FILE_BYTES + 1)
        if not data:
            return None, f"{field['label']} includes an empty file."
        if len(data) > MAX_FILE_BYTES:
            return None, f"{original} is larger than 8 MB."
        mime, sniffed_ext, kind = sniff_kind(data, original)
        ext = Path(original).suffix.lower() or sniffed_ext
        if ext == ".jpeg":
            ext = ".jpg"
        if not mime or ext not in allowed:
            return None, f"{original} is not an accepted file type for {field['label']}."
        stored = f"{uuid.uuid4().hex}_{original}"
        if not stored.lower().endswith(ext) and ext:
            stored = stored + ext
        stored = sanitize_filename(stored)
        path = dest_dir / stored
        path.write_bytes(data)
        saved.append(
            {
                "id": uuid.uuid4().hex,
                "field_id": field["id"],
                "original_name": original,
                "filename": stored,
                "content_type": mime,
                "kind": kind,
                "size": len(data),
                "url": f"/api/admin/applications/{app_id}/files/{stored}",
            }
        )
    return saved, None


def normalize_answer(field, value):
    field_type = field["type"]
    if field_type == "multi_select":
        if value in (None, ""):
            return []
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
                if isinstance(parsed, list):
                    value = parsed
                else:
                    value = [value]
            except json.JSONDecodeError:
                value = [part.strip() for part in value.split(",") if part.strip()]
        if not isinstance(value, list):
            value = [value]
        return [as_text(item) for item in value if as_text(item)]
    if field_type == "yes_no":
        if value in (None, ""):
            return ""
        text = as_text(value).lower()
        if text in {"yes", "true", "1", "y"}:
            return "yes"
        if text in {"no", "false", "0", "n"}:
            return "no"
        return as_text(value)
    if field_type == "checkbox":
        if value in (None, "", False, 0, "0"):
            return ""
        return "yes" if as_bool(value) else ""
    if field_type == "number":
        if value in (None, ""):
            return ""
        try:
            number = float(str(value).strip().replace(",", ""))
        except (TypeError, ValueError):
            return as_text(value)
        if number.is_integer():
            return int(number)
        return number
    if field_type == "file_upload":
        return value if isinstance(value, list) else []
    return as_text(value)


def validate_answers(schema, raw_answers, files, house_lookup):
    answers_in = raw_answers if isinstance(raw_answers, dict) else {}
    answers = {}
    pending_files = {}
    for field in schema.get("fields") or []:
        field_id = field["id"]
        field_type = field["type"]
        if field_type == "file_upload":
            uploads = collect_uploads(files, field)
            pending_files[field_id] = uploads
            answers[field_id] = []
            if field.get("required") and not uploads:
                return None, None, f"{field['label']} is required."
            continue
        value = answers_in.get(field_id)
        if value is None and field.get("maps_to"):
            value = answers_in.get(field["maps_to"])
        if value in (None, "") and field.get("default"):
            value = field.get("default")
        normalized = normalize_answer(field, value)
        empty = normalized in ("", [], None)
        if field.get("required") and empty:
            return None, None, f"{field['label']} is required."
        if empty:
            answers[field_id] = [] if field_type == "multi_select" else ""
            continue
        if field_type == "number":
            if not isinstance(normalized, (int, float)):
                return None, None, f"{field['label']} must be a number."
            if field.get("min") is not None and normalized < field["min"]:
                return None, None, f"{field['label']} must be at least {field['min']}."
        if field_type == "date" and not DATE_RE.match(str(normalized)):
            return None, None, f"{field['label']} must be a valid date."
        if field_type == "yes_no" and normalized not in {"yes", "no"}:
            return None, None, f"{field['label']} must be Yes or No."
        if field_type in OPTION_TYPES:
            if field.get("options_source") == "houses":
                house = house_lookup(normalized)
                if not house:
                    return None, None, "Select an available listing."
            else:
                allowed = set(field.get("options") or [])
                values = normalized if field_type == "multi_select" else [normalized]
                if any(item not in allowed for item in values):
                    return None, None, f"{field['label']} has an invalid option."
        if field_id in EMAIL_HINTS or field.get("maps_to") in EMAIL_HINTS or "email" in field["label"].lower():
            if not EMAIL_RE.match(str(normalized)):
                return None, None, "Enter a valid email address."
        if isinstance(normalized, str) and len(normalized) > MAX_TEXT:
            return None, None, f"{field['label']} is too long."
        answers[field_id] = normalized
    return answers, pending_files, None


def _answer_for_keys(schema, answers, payload, keys):
    payload = payload or {}
    answers = answers or {}
    wanted = set(keys)
    for field in schema.get("fields") or []:
        field_keys = {field.get("id"), field.get("maps_to")}
        if field_keys & wanted:
            value = answers.get(field["id"])
            if value not in (None, "", []):
                return as_text(value)
    for key in keys:
        if payload.get(key):
            return as_text(payload.get(key))
        if answers.get(key):
            return as_text(answers.get(key))
    return ""


def extract_identity(schema, answers, payload):
    payload = payload or {}
    answers = answers or {}

    def from_hints(hints, label_bits, skip_ids=()):
        skip = set(skip_ids)
        for field in schema.get("fields") or []:
            field_id = field.get("id")
            if field_id in skip:
                continue
            keys = {field_id, field.get("maps_to")}
            label = (field.get("label") or "").lower()
            if keys & set(hints) or any(bit in label for bit in label_bits):
                value = answers.get(field["id"])
                if value not in (None, "", []):
                    return as_text(value)
        for key in hints:
            if payload.get(key):
                return as_text(payload.get(key))
            if answers.get(key):
                return as_text(answers.get(key))
        return ""

    full_name = _answer_for_keys(schema, answers, payload, ("full_name",))
    if not full_name:
        first_name = _answer_for_keys(schema, answers, payload, FIRST_NAME_HINTS)
        last_name = _answer_for_keys(schema, answers, payload, LAST_NAME_HINTS)
        full_name = " ".join(part for part in (first_name, last_name) if part).strip()
    if not full_name:
        full_name = from_hints(NAME_HINTS, ("full name", "your name", "applicant name"))
    email = _answer_for_keys(schema, answers, payload, EMAIL_HINTS) or from_hints(EMAIL_HINTS, ("email",))
    phone = _answer_for_keys(schema, answers, payload, ("phone",)) or from_hints(
        PHONE_HINTS,
        ("phone", "mobile"),
        skip_ids=("emergency_phone", "reference_phone", "prev_landlord"),
    )
    return full_name, email, phone


def _joined_address(answers):
    parts = [
        as_text(answers.get("current_street")),
        as_text(answers.get("current_city")),
        as_text(answers.get("current_state")),
        as_text(answers.get("current_zip")),
    ]
    street, city, state, zip_code = parts
    city_line = ", ".join(part for part in (city, " ".join(part for part in (state, zip_code) if part)) if part)
    return ", ".join(part for part in (street, city_line) if part)


def legacy_columns(schema, answers):
    mapped = {
        "move_in_date": "",
        "lease_term": "",
        "occupants": None,
        "pets_details": "",
        "employment": "",
        "monthly_income": "",
        "current_address": "",
        "notes": "",
        "house_id": "",
    }
    aliases = {
        "pets": "pets_details",
        "pets_details": "pets_details",
        "employer": "employment",
        "employment": "employment",
        "current_address": "current_address",
        "notes": "notes",
        "leaving_reason": "notes",
    }
    for field in schema.get("fields") or []:
        target = field.get("maps_to") or field["id"]
        key = None
        if target in mapped:
            key = target
        elif field["id"] in mapped:
            key = field["id"]
        elif target in aliases:
            key = aliases[target]
        elif field["id"] in aliases:
            key = aliases[field["id"]]
        if not key:
            continue
        value = answers.get(field["id"])
        if key == "occupants":
            mapped[key] = int(value) if isinstance(value, (int, float)) else None
        elif key == "house_id":
            mapped[key] = as_text(value)
        elif value not in (None, "", []):
            mapped[key] = as_text(value) if not isinstance(value, list) else ", ".join(as_text(item) for item in value)
    if not mapped["current_address"]:
        mapped["current_address"] = _joined_address(answers)
    if mapped["occupants"] is None:
        occupants_text = as_text(answers.get("other_occupants"))
        if occupants_text:
            mapped["notes"] = mapped["notes"] or occupants_text
    return mapped


def synthesize_legacy_answers(row):
    answers = {
        "full_name": row["full_name"],
        "email": row["email"],
        "phone": row["phone"],
        "house_id": row["house_id"] or "",
        "move_in_date": row["move_in_date"],
        "lease_term": row["lease_term"],
        "occupants": row["occupants"] if row["occupants"] is not None else "",
        "pets_details": row["pets_details"],
        "employment": row["employment"],
        "monthly_income": row["monthly_income"],
        "current_address": row["current_address"],
        "notes": row["notes"],
    }
    snapshot = default_schema()
    return answers, snapshot, []


def application_payload(row, house=None):
    answers = parse_json_value(_row_get(row, "answers_json"), None)
    attachments = parse_json_value(_row_get(row, "attachments_json"), None)
    snapshot = parse_json_value(_row_get(row, "form_snapshot_json"), None)
    if not isinstance(answers, dict) or not answers:
        answers, snapshot, attachments = synthesize_legacy_answers(row)
    if not isinstance(snapshot, dict) or not snapshot.get("fields"):
        snapshot = default_schema()
    if not isinstance(attachments, list):
        attachments = []
    house_id = row["house_id"]
    return {
        "id": row["id"],
        "reference_id": row["reference_id"],
        "house_id": house_id,
        "house_title": house["title"] if house else "",
        "house_address": house["address"] if house else "",
        "full_name": row["full_name"],
        "email": row["email"],
        "phone": row["phone"],
        "move_in_date": row["move_in_date"],
        "lease_term": row["lease_term"],
        "occupants": row["occupants"],
        "pets_details": row["pets_details"],
        "employment": row["employment"],
        "monthly_income": row["monthly_income"],
        "current_address": row["current_address"],
        "notes": row["notes"],
        "status": row["status"],
        "admin_notes": row["admin_notes"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "answers": answers,
        "attachments": attachments,
        "form_snapshot": snapshot,
        "file_count": len(attachments),
    }


def _row_get(row, key, default=""):
    try:
        value = row[key]
    except (IndexError, KeyError):
        return default
    return default if value is None else value


def display_answer(field, value, attachments, house_label=""):
    field_type = field.get("type")
    if field_type == "file_upload":
        names = [
            item.get("original_name") or item.get("filename")
            for item in attachments
            if item.get("field_id") == field.get("id")
        ]
        return ", ".join(names) if names else "—"
    if field_type == "multi_select":
        if isinstance(value, list) and value:
            return ", ".join(as_text(item) for item in value)
        return "—"
    if field_type == "yes_no":
        if value == "yes":
            return "Yes"
        if value == "no":
            return "No"
        return "—"
    if field_type == "checkbox":
        return "Yes" if value in {"yes", True, "true", "1", "on"} else "No"
    if field.get("options_source") == "houses":
        return house_label or as_text(value) or "—"
    if value in (None, "", []):
        return "—"
    return as_text(value)


def attachment_path(upload_root, app_id, filename):
    if not SAFE_STORED_NAME.match(filename or ""):
        return None
    root = (Path(upload_root) / "applications" / app_id).resolve()
    path = (root / filename).resolve()
    if path.parent != root or not path.exists():
        return None
    return path


def cleanup_application_files(upload_root, app_id):
    folder = Path(upload_root) / "applications" / app_id
    if not folder.exists():
        return
    for path in folder.glob("*"):
        try:
            path.unlink()
        except OSError:
            pass
    try:
        folder.rmdir()
    except OSError:
        pass


def _pdf_styles():
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.colors import Color, HexColor

    styles = getSampleStyleSheet()
    ink = HexColor("#2C211C")
    muted = HexColor("#6B564A")
    terracotta = HexColor("#9E3F2C")
    styles.add(
        ParagraphStyle(
            name="Brand",
            parent=styles["Title"],
            fontName="Times-Bold",
            fontSize=20,
            textColor=terracotta,
            spaceAfter=4,
            alignment=TA_LEFT,
        )
    )
    styles.add(
        ParagraphStyle(
            name="Meta",
            parent=styles["Normal"],
            fontName="Times-Roman",
            fontSize=10,
            textColor=muted,
            leading=14,
            spaceAfter=2,
        )
    )
    styles.add(
        ParagraphStyle(
            name="Question",
            parent=styles["Normal"],
            fontName="Times-Bold",
            fontSize=11,
            textColor=ink,
            leading=14,
            spaceBefore=8,
            spaceAfter=2,
        )
    )
    styles.add(
        ParagraphStyle(
            name="Answer",
            parent=styles["Normal"],
            fontName="Times-Roman",
            fontSize=11,
            textColor=ink,
            leading=15,
            spaceAfter=4,
        )
    )
    styles.add(
        ParagraphStyle(
            name="SectionHead",
            parent=styles["Heading2"],
            fontName="Times-Bold",
            fontSize=13,
            textColor=terracotta,
            spaceBefore=12,
            spaceAfter=6,
        )
    )
    return styles, Color, HexColor


def _escape_pdf(text):
    return (
        as_text(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def build_application_pdf(application, upload_root, brand_name="Openporch Homes"):
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.units import inch
    from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, HRFlowable
    from reportlab.lib.colors import HexColor

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        leftMargin=0.75 * inch,
        rightMargin=0.75 * inch,
        topMargin=0.7 * inch,
        bottomMargin=0.7 * inch,
        title=f"{brand_name} application {application.get('reference_id') or ''}",
    )
    styles, _Color, HexColor = _pdf_styles()
    story = [
        Paragraph(_escape_pdf(brand_name), styles["Brand"]),
        Paragraph("Rental application", styles["SectionHead"]),
        HRFlowable(width="100%", thickness=1, color=HexColor("#E4D3BE"), spaceAfter=8),
        Paragraph(f"Reference: {_escape_pdf(application.get('reference_id'))}", styles["Meta"]),
        Paragraph(f"Applicant: {_escape_pdf(application.get('full_name') or 'Applicant')}", styles["Meta"]),
        Paragraph(f"Email: {_escape_pdf(application.get('email') or '—')}", styles["Meta"]),
        Paragraph(f"Phone: {_escape_pdf(application.get('phone') or '—')}", styles["Meta"]),
        Paragraph(
            f"Property: {_escape_pdf(application.get('house_title') or application.get('house_address') or 'No house selected')}",
            styles["Meta"],
        ),
        Paragraph(f"Submitted: {_escape_pdf(application.get('created_at') or '')}", styles["Meta"]),
        Paragraph(f"Status: {_escape_pdf(application.get('status') or 'new')}", styles["Meta"]),
        Spacer(1, 8),
        Paragraph("Questions and answers", styles["SectionHead"]),
    ]
    snapshot = application.get("form_snapshot") or default_schema()
    answers = application.get("answers") or {}
    attachments = application.get("attachments") or []
    house_label = application.get("house_title") or application.get("house_address") or ""
    current_section = None
    for field in snapshot.get("fields") or []:
        section = as_text(field.get("section"))
        if section and section != current_section:
            story.append(Paragraph(_escape_pdf(section), styles["SectionHead"]))
            current_section = section
        value = answers.get(field["id"])
        story.append(Paragraph(_escape_pdf(field.get("label") or field["id"]), styles["Question"]))
        story.append(
            Paragraph(
                _escape_pdf(display_answer(field, value, attachments, house_label)).replace("\n", "<br/>"),
                styles["Answer"],
            )
        )
    if attachments:
        story.append(Paragraph("Uploaded images and files", styles["SectionHead"]))
        for item in attachments:
            name = item.get("original_name") or item.get("filename") or "file"
            story.append(Paragraph(_escape_pdf(name), styles["Answer"]))
            path = attachment_path(upload_root, application["id"], item.get("filename") or "")
            if path and (item.get("kind") == "image" or str(item.get("content_type") or "").startswith("image/")):
                try:
                    preview = _pdf_image(path)
                    if preview:
                        story.append(preview)
                        story.append(Spacer(1, 8))
                except Exception:
                    story.append(Paragraph("Image preview unavailable.", styles["Meta"]))
    else:
        story.append(Paragraph("No files were uploaded with this application.", styles["Meta"]))
    doc.build(story)
    return buffer.getvalue()


def _pdf_image(path):
    from reportlab.platypus import Image
    from reportlab.lib.units import inch
    from PIL import Image as PILImage

    with PILImage.open(path) as image:
        image = image.convert("RGB") if image.mode not in {"RGB", "L"} else image
        width, height = image.size
        max_w, max_h = 6.4 * inch, 3.6 * inch
        ratio = min(max_w / float(width), max_h / float(height), 1.0)
        draw_w, draw_h = width * ratio, height * ratio
        tmp = io.BytesIO()
        image.save(tmp, format="JPEG", quality=82)
        tmp.seek(0)
        preview = Image(tmp, width=draw_w, height=draw_h)
        preview.hAlign = "LEFT"
        return preview


def application_folder_name(application):
    app_id = application.get("id") or "application"
    name = safe_folder_name(application.get("full_name") or "applicant")
    return f"{app_id}_{name}"


def build_applications_zip(applications, upload_root, brand_name="Openporch Homes"):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for application in applications:
            folder = application_folder_name(application)
            pdf_bytes = build_application_pdf(application, upload_root, brand_name=brand_name)
            archive.writestr(f"{folder}/application.pdf", pdf_bytes)
            for item in application.get("attachments") or []:
                filename = item.get("filename") or ""
                path = attachment_path(upload_root, application["id"], filename)
                if not path:
                    continue
                original = sanitize_filename(item.get("original_name") or filename)
                archive.write(path, f"{folder}/attachments/{original}")
    return buffer.getvalue()


def parse_submission(request):
    files = request.files
    content_type = (request.content_type or "").lower()
    if "multipart/form-data" in content_type:
        payload = {key: request.form.get(key) for key in request.form.keys()}
        raw_answers = payload.get("answers")
        answers = parse_json_value(raw_answers, None) if raw_answers else dict(payload)
        if not isinstance(answers, dict):
            answers = dict(payload)
        return payload, answers, files
    payload = request.get_json(silent=True) or {}
    if isinstance(payload.get("answers"), dict):
        answers = dict(payload.get("answers"))
        for key, value in payload.items():
            if key != "answers" and key not in answers:
                answers[key] = value
    else:
        answers = dict(payload)
    return payload, answers, files
