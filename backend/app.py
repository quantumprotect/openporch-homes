"""
Openporch Homes — Flask + SQLite API.

PythonAnywhere-portable: Flask, flask-cors, and the Python standard library only.
Gemini lookups use urllib.request against the Generative Language REST API.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import smtplib
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from email.mime.text import MIMEText
from functools import wraps
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from flask import Flask, g, jsonify, request, send_from_directory
from flask_cors import CORS

BASE_DIR = Path(__file__).resolve().parent

HOUSE_STATUSES = ("pending", "delisted", "public")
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
)
NOTIFY_KEYS = (
    "notify_visit",
    "notify_house_view",
    "notify_phone_view",
    "notify_application",
    "notify_signup",
)
ADMIN_SETTING_KEYS = SETTING_KEYS + NOTIFY_KEYS + (
    "discord_webhook_url",
    "signup_verification_mode",
)
PUBLIC_SETTING_KEYS = SETTING_KEYS + ("signup_verification_mode",)
DEFAULT_PHONE = "(442) 439-3098"
DEFAULT_OFFICE_ADDRESS = "Carmel-by-the-Sea, CA 93921 (Online Leasing Office — By Appointment)"
PLACEHOLDER_PHONES = {"", "Available on request"}
PLACEHOLDER_ADDRESSES = {"", "California"}
DEFAULT_SETTINGS = {
    "brand_name": "Openporch Homes",
    "tagline": "California rentals, listed with care.",
    "agent_name": "Openporch Homes",
    "email": "hello@openporchhomes.com",
    "phone": DEFAULT_PHONE,
    "office_address": DEFAULT_OFFICE_ADDRESS,
    "hours": "Monday–Saturday, 9:00 a.m. – 6:00 p.m. PT",
    "license_note": "Ask the office for current California DRE licensing details.",
    "hero_headline": "Find a California rental that feels like home.",
    "hero_subcopy": "Browse available homes, save favorites, apply online, and chat with an agent.",
    "about_copy": "Openporch Homes helps renters find residential homes across California. Every listing is reviewed before it appears on this site.",
    "discord_webhook_url": "",
    "notify_visit": "1",
    "notify_house_view": "1",
    "notify_phone_view": "1",
    "notify_application": "1",
    "notify_signup": "1",
    "signup_verification_mode": "robot",
    "admin_password_hash": "",
}
GEMINI_BACKOFF = (2, 5, 10)
MAX_IMAGE_BYTES = 8 * 1024 * 1024
IMAGE_TIMEOUT = 10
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


def sniff_image(data):
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return "image/gif", ".gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", ".webp"
    return None, None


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
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL | re.IGNORECASE)
    if fenced:
        return json.loads(fenced.group(1))
    start = raw.find("{")
    end = raw.rfind("}")
    if start >= 0 and end > start:
        return json.loads(raw[start : end + 1])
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
        value = [value]
    urls = []
    for item in value:
        url = str(item).strip()
        if url.startswith("http://") or url.startswith("https://"):
            urls.append(url)
    return urls


def pet_friendly(policy):
    text = (policy or "").lower()
    if not text:
        return False
    if any(token in text for token in ("no pet", "not allowed", "pets not", "no dogs", "no cats")):
        return False
    return any(token in text for token in ("pet", "dog", "cat", "allowed", "welcome", "ok", "friendly"))


def public_house(row, include_private=False):
    photos = json.loads(row["photos"] or "[]")
    amenities = json.loads(row["amenities"] or "[]")
    data = {
        "id": row["id"],
        "title": row["title"],
        "address": row["address"],
        "city": row["city"],
        "state": row["state"],
        "zip_code": row["zip_code"],
        "neighborhood": row["neighborhood"],
        "rent_price": row["rent_price"],
        "deposit": row["deposit"],
        "beds": row["beds"],
        "baths": row["baths"],
        "sqft": row["sqft"],
        "property_type": row["property_type"],
        "year_built": row["year_built"],
        "available_date": row["available_date"],
        "pet_policy": row["pet_policy"],
        "parking": row["parking"],
        "lease_term": row["lease_term"],
        "description": row["description"],
        "amenities": amenities,
        "zillow_url": row["zillow_url"],
        "virtual_tour_url": row["virtual_tour_url"],
        "photos": photos,
        "cover_url": next((p.get("url") for p in photos if p.get("cover")), photos[0]["url"] if photos else ""),
        "status": row["status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "pet_friendly": pet_friendly(row["pet_policy"]),
        "has_virtual_tour": bool(row["virtual_tour_url"]),
        "is_new": _is_new(row["created_at"]),
    }
    if include_private:
        data["ai_notes"] = row["ai_notes"]
        data["photo_urls"] = json.loads(row["photo_urls"] or "[]")
    return data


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
        GEMINI_MODEL=os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite",
        GEMINI_FALLBACK_MODEL=os.environ.get("GEMINI_FALLBACK_MODEL") or "gemini-3.1-flash-lite",
        GEMINI_DAILY_CAP=int(os.environ.get("GEMINI_DAILY_CAP") or "200"),
        GEMINI_PACE_SECONDS=float(os.environ.get("GEMINI_PACE_SECONDS") or "0.4"),
        CORS_ORIGINS=os.environ.get("CORS_ORIGINS") or "*",
        TESTING=False,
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

    def db():
        if "db" not in g:
            conn = sqlite3.connect(app.config["DATABASE"])
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            g.db = conn
        return g.db

    @app.teardown_appcontext
    def close_db(_exc):
        conn = g.pop("db", None)
        if conn is not None:
            conn.close()

    def init_db():
        conn = sqlite3.connect(app.config["DATABASE"])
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
                photos TEXT NOT NULL DEFAULT '[]',
                photo_urls TEXT NOT NULL DEFAULT '[]',
                ai_notes TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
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
            CREATE TABLE IF NOT EXISTS gemini_usage (
                day TEXT PRIMARY KEY,
                calls INTEGER NOT NULL DEFAULT 0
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
            """
        )
        for key, value in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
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
        conn.commit()
        conn.close()

    init_db()

    def json_error(message, status=400):
        return jsonify({"ok": False, "error": message}), status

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

    def current_renter():
        parsed = parse_token(bearer_token())
        if not parsed or parsed.get("kind") != "renter":
            return None
        return db().execute("SELECT * FROM renters WHERE id = ?", (parsed["id"],)).fetchone()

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
        db().execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, as_text(value)),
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
        forwarded = request.headers.get("X-Forwarded-For", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
        return request.remote_addr or "unknown"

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

    def save_photos(house_id, photos):
        db().execute(
            "UPDATE houses SET photos = ?, updated_at = ? WHERE id = ?",
            (json.dumps(photos), utc_now(), house_id),
        )
        db().commit()

    def cleanup_photos(photos):
        upload_root = Path(app.config["UPLOAD_DIR"]).resolve()
        for photo in photos or []:
            filename = photo.get("filename") or ""
            if not filename or not SAFE_FILENAME.match(filename):
                continue
            path = (upload_root / filename).resolve()
            if path.parent == upload_root and path.exists():
                try:
                    path.unlink()
                except OSError:
                    pass

    def write_image_bytes(data, content_type_hint=""):
        mime, ext = sniff_image(data)
        if not mime:
            guessed = (content_type_hint or "").split(";")[0].strip().lower()
            if guessed in {"image/jpeg", "image/png", "image/webp", "image/gif"}:
                ext = { "image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}[guessed]
                mime = guessed
            else:
                return None
        filename = f"{uuid.uuid4().hex}{ext}"
        dest = Path(app.config["UPLOAD_DIR"]) / filename
        dest.write_bytes(data)
        return {
            "id": uuid.uuid4().hex,
            "filename": filename,
            "url": f"/api/uploads/{filename}",
            "content_type": mime,
            "cover": False,
        }

    def download_image(url):
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"}:
            return None, "unsupported url"
        req = Request(url, headers={"User-Agent": BROWSER_UA, "Accept": "image/*,*/*;q=0.8"})
        try:
            with urlopen(req, timeout=IMAGE_TIMEOUT) as resp:
                content_type = resp.headers.get("Content-Type", "")
                data = resp.read(MAX_IMAGE_BYTES + 1)
        except (HTTPError, URLError, TimeoutError, ValueError, OSError) as exc:
            return None, str(exc)
        if len(data) > MAX_IMAGE_BYTES:
            return None, "image too large"
        photo = write_image_bytes(data, content_type)
        if not photo:
            return None, "not an image"
        photo["source_url"] = url
        return photo, None

    def attach_downloaded_photos(photo_urls):
        photos = []
        skipped = []
        for url in photo_urls:
            photo, reason = download_image(url)
            if photo:
                photos.append(photo)
            else:
                skipped.append({"url": url, "reason": reason})
        if photos:
            photos[0]["cover"] = True
        return photos, skipped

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
        candidates = payload.get("candidates") or []
        if not candidates:
            raise ValueError(payload.get("error", {}).get("message") or "Gemini returned no candidates")
        parts = (((candidates[0] or {}).get("content") or {}).get("parts")) or []
        texts = [part.get("text", "") for part in parts if part.get("text")]
        return "\n".join(texts).strip()

    def gemini_request(model, prompt, use_search):
        api_key = app.config["GEMINI_API_KEY"] or os.environ.get("GEMINI_API_KEY") or ""
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured.")
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent"
        )
        body = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.2, "maxOutputTokens": 4096},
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
        try:
            with urlopen(req, timeout=60) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw), None
        except HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            return None, {"status": exc.code, "body": err_body}
        except (URLError, TimeoutError, json.JSONDecodeError) as exc:
            return None, {"status": 0, "body": str(exc)}

    def gemini_lookup_json(prompt):
        if gemini_calls_today() >= int(app.config["GEMINI_DAILY_CAP"]):
            raise RuntimeError("Daily Gemini lookup cap reached. Try again tomorrow.")
        primary = app.config["GEMINI_MODEL"]
        fallback = app.config["GEMINI_FALLBACK_MODEL"]
        models = [primary, fallback, primary, fallback]
        last_error = "Gemini lookup failed."
        for attempt in range(4):
            pace()
            model = models[attempt]
            bump_gemini_usage()
            payload, error = gemini_request(model, prompt, use_search=True)
            if error and error.get("status") == 400:
                payload, error = gemini_request(model, prompt, use_search=False)
            if payload:
                try:
                    text = extract_gemini_text(payload)
                    return parse_json_payload(text)
                except (ValueError, json.JSONDecodeError, KeyError) as exc:
                    last_error = str(exc)
            else:
                last_error = (error or {}).get("body") or last_error
            if attempt < 3 and not app.config.get("TESTING"):
                time.sleep(GEMINI_BACKOFF[attempt])
        raise RuntimeError(last_error)

    def lookup_prompt(address):
        return f"""
Look up this California residential rental address on Zillow and other public real estate listings using Google Search:
{address}

Return ONLY a JSON object with these keys:
title, address, city, state, zip_code, neighborhood, rent_price, deposit, beds, baths, sqft,
property_type, year_built, available_date, pet_policy, parking, lease_term, description,
amenities, zillow_url, virtual_tour_url, photo_urls, ai_notes.

Rules:
- state should be "CA" unless the listing clearly says otherwise.
- rent_price and deposit are monthly USD numbers with no currency symbols.
- amenities is an array of short strings.
- photo_urls is an array of direct http(s) image URLs when available.
- Use null or empty string when a field is unknown.
- Do not invent a listing that you cannot find; still return the address fields you can confirm and explain gaps in ai_notes.
""".strip()

    def normalize_lookup(data, fallback_address):
        amenities = as_amenities(data.get("amenities"))
        photo_urls = as_url_list(data.get("photo_urls"))
        state = as_text(data.get("state")) or "CA"
        if len(state) > 2:
            state = "CA" if "california" in state.lower() else state[:2].upper()
        return {
            "title": as_text(data.get("title")) or as_text(data.get("address")) or fallback_address,
            "address": as_text(data.get("address")) or fallback_address,
            "city": as_text(data.get("city")),
            "state": state or "CA",
            "zip_code": as_text(data.get("zip_code") or data.get("zip")),
            "neighborhood": as_text(data.get("neighborhood")),
            "rent_price": as_number(data.get("rent_price") or data.get("rent")),
            "deposit": as_number(data.get("deposit")),
            "beds": as_number(data.get("beds")),
            "baths": as_number(data.get("baths")),
            "sqft": as_number(data.get("sqft")),
            "property_type": as_text(data.get("property_type")),
            "year_built": as_number(data.get("year_built")),
            "available_date": as_text(data.get("available_date")),
            "pet_policy": as_text(data.get("pet_policy")),
            "parking": as_text(data.get("parking")),
            "lease_term": as_text(data.get("lease_term")),
            "description": as_text(data.get("description")),
            "amenities": amenities,
            "zillow_url": as_text(data.get("zillow_url")),
            "virtual_tour_url": as_text(data.get("virtual_tour_url")),
            "photo_urls": photo_urls,
            "ai_notes": as_text(data.get("ai_notes")),
        }

    def insert_house(fields, status="pending"):
        house_id = uuid.uuid4().hex
        now = utc_now()
        photos = fields.get("photos") or []
        db().execute(
            """
            INSERT INTO houses (
                id, title, address, city, state, zip_code, neighborhood, rent_price, deposit,
                beds, baths, sqft, property_type, year_built, available_date, pet_policy, parking,
                lease_term, description, amenities, zillow_url, virtual_tour_url, photos, photo_urls,
                ai_notes, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                house_id,
                fields.get("title") or "",
                fields.get("address") or "",
                fields.get("city") or "",
                fields.get("state") or "CA",
                fields.get("zip_code") or "",
                fields.get("neighborhood") or "",
                fields.get("rent_price"),
                fields.get("deposit"),
                fields.get("beds"),
                fields.get("baths"),
                fields.get("sqft"),
                fields.get("property_type") or "",
                fields.get("year_built"),
                fields.get("available_date") or "",
                fields.get("pet_policy") or "",
                fields.get("parking") or "",
                fields.get("lease_term") or "",
                fields.get("description") or "",
                json.dumps(fields.get("amenities") or []),
                fields.get("zillow_url") or "",
                fields.get("virtual_tour_url") or "",
                json.dumps(photos),
                json.dumps(fields.get("photo_urls") or []),
                fields.get("ai_notes") or "",
                status,
                now,
                now,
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
                updates[field] = json.dumps(as_amenities(value))
            elif field in NUMERIC_FIELDS:
                updates[field] = as_number(value)
            elif field == "status":
                status = as_text(value)
                if status not in HOUSE_STATUSES:
                    raise ValueError("Invalid house status.")
                updates[field] = status
            else:
                updates[field] = as_text(value)
        if "photos" in payload and isinstance(payload["photos"], list):
            updates["photos"] = json.dumps(payload["photos"])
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
        raw = gemini_lookup_json(lookup_prompt(address))
        fields = normalize_lookup(raw if isinstance(raw, dict) else {}, address)
        photos, skipped = attach_downloaded_photos(fields.get("photo_urls") or [])
        fields["photos"] = photos
        row = insert_house(fields, status="pending")
        house = public_house(row, include_private=True)
        return {
            "ok": True,
            "house": house,
            "photos_downloaded": len(photos),
            "photos_skipped": skipped,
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
        return {
            "id": row["id"],
            "reference_id": row["reference_id"],
            "house_id": row["house_id"],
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
        }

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

    @app.get("/api/houses")
    def list_public_houses():
        rows = db().execute(
            "SELECT * FROM houses WHERE status = 'public' ORDER BY created_at DESC"
        ).fetchall()
        houses = filter_public_houses(rows)
        return jsonify({"ok": True, "houses": houses, "count": len(houses)})

    @app.get("/api/houses/<house_id>")
    def public_house_detail(house_id):
        row = house_row(house_id)
        if not row or row["status"] != "public":
            return json_error("Listing not found.", 404)
        return jsonify({"ok": True, "house": public_house(row)})

    @app.get("/api/uploads/<filename>")
    def uploaded_file(filename):
        if not SAFE_FILENAME.match(filename):
            return json_error("Invalid filename.", 400)
        directory = Path(app.config["UPLOAD_DIR"])
        path = directory / filename
        if not path.exists():
            return json_error("File not found.", 404)
        mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        return send_from_directory(directory, filename, mimetype=mime)

    @app.post("/api/applications")
    def create_application():
        payload = request.get_json(silent=True) or {}
        full_name = as_text(payload.get("full_name"))
        email = as_text(payload.get("email"))
        phone = as_text(payload.get("phone"))
        house_id = as_text(payload.get("house_id"))
        if not full_name or not email or not phone:
            return json_error("Full name, email, and phone are required.")
        if not EMAIL_RE.match(email):
            return json_error("Enter a valid email address.")
        if house_id:
            house = house_row(house_id)
            if not house or house["status"] != "public":
                return json_error("Select an available listing.")
        occupants = as_number(payload.get("occupants"))
        app_id = uuid.uuid4().hex
        reference = "OPH-" + secrets.token_hex(3).upper()
        now = utc_now()
        db().execute(
            """
            INSERT INTO applications (
                id, reference_id, house_id, full_name, email, phone, move_in_date, lease_term,
                occupants, pets_details, employment, monthly_income, current_address, notes,
                status, admin_notes, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', '', ?, ?)
            """,
            (
                app_id,
                reference,
                house_id or None,
                full_name,
                email,
                phone,
                as_text(payload.get("move_in_date")),
                as_text(payload.get("lease_term")),
                int(occupants) if occupants is not None else None,
                as_text(payload.get("pets_details")),
                as_text(payload.get("employment")),
                as_text(payload.get("monthly_income")),
                as_text(payload.get("current_address")),
                as_text(payload.get("notes")),
                now,
                now,
            ),
        )
        db().commit()
        renter = current_renter()
        house = house_row(house_id) if house_id else None
        fields = house_alert_fields(house) if house else [{"name": "Listing", "value": "No house selected"}]
        fields.extend(
            [
                {"name": "Applicant", "value": full_name, "inline": True},
                {"name": "Email", "value": email, "inline": True},
                {"name": "Phone", "value": phone, "inline": True},
                {"name": "Move-in date", "value": as_text(payload.get("move_in_date")) or "—", "inline": True},
                {"name": "Occupants", "value": str(int(occupants) if occupants is not None else "—"), "inline": True},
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
                "gemini_calls_today": gemini_calls_today(),
                "gemini_daily_cap": app.config["GEMINI_DAILY_CAP"],
                "gemini_configured": bool(app.config["GEMINI_API_KEY"] or os.environ.get("GEMINI_API_KEY")),
            }
        )

    @app.post("/api/admin/lookup")
    @require_admin
    def admin_lookup():
        payload = request.get_json(silent=True) or {}
        try:
            result = lookup_and_create(payload.get("address"))
        except ValueError as exc:
            return json_error(str(exc))
        except RuntimeError as exc:
            return json_error(str(exc), 502)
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
                    }
                )
            except (ValueError, RuntimeError) as exc:
                results.append({"address": as_text(address), "ok": False, "error": str(exc)})
        succeeded = sum(1 for item in results if item["ok"])
        return jsonify(
            {
                "ok": True,
                "results": results,
                "succeeded": succeeded,
                "failed": len(results) - succeeded,
            }
        )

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
        houses = [public_house(row, include_private=True) for row in rows]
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
        fields["state"] = as_text(payload.get("state")) or "CA"
        fields["photos"] = []
        fields["photo_urls"] = as_url_list(payload.get("photo_urls"))
        row = insert_house(fields, status=status)
        return jsonify({"ok": True, "house": public_house(row, include_private=True)}), 201

    @app.get("/api/admin/houses/<house_id>")
    @require_admin
    def admin_get_house(house_id):
        row = house_row(house_id)
        if not row:
            return json_error("House not found.", 404)
        return jsonify({"ok": True, "house": public_house(row, include_private=True)})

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
        return jsonify({"ok": True, "house": public_house(updated, include_private=True)})

    @app.delete("/api/admin/houses/<house_id>")
    @require_admin
    def admin_delete_house(house_id):
        row = house_row(house_id)
        if not row:
            return json_error("House not found.", 404)
        cleanup_photos(json.loads(row["photos"] or "[]"))
        db().execute("DELETE FROM houses WHERE id = ?", (house_id,))
        db().commit()
        return jsonify({"ok": True})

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
        return jsonify({"ok": True, "house": public_house(house_row(house_id), include_private=True)})

    @app.post("/api/admin/houses/<house_id>/discard")
    @require_admin
    def admin_discard_house(house_id):
        row = house_row(house_id)
        if not row:
            return json_error("House not found.", 404)
        if row["status"] != "pending":
            return json_error("Only pending houses can be discarded.")
        cleanup_photos(json.loads(row["photos"] or "[]"))
        db().execute("DELETE FROM houses WHERE id = ?", (house_id,))
        db().commit()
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
        return jsonify({"ok": True, "house": public_house(house_row(house_id), include_private=True)})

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
        for url in urls:
            photo, reason = download_image(url)
            if photo:
                added.append(photo)
            else:
                skipped.append({"url": url, "reason": reason})
        photos.extend(added)
        if photos and not any(item.get("cover") for item in photos):
            photos[0]["cover"] = True
        save_photos(house_id, photos)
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
        for item in next_photos:
            item["cover"] = bool(cover_id) and item.get("id") == cover_id
        if next_photos and not any(item.get("cover") for item in next_photos):
            next_photos[0]["cover"] = True
        save_photos(house_id, next_photos)
        return jsonify({"ok": True, "house": public_house(house_row(house_id), include_private=True)})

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
        cleanup_photos([removed])
        if remaining and not any(item.get("cover") for item in remaining):
            remaining[0]["cover"] = True
        save_photos(house_id, remaining)
        return jsonify({"ok": True, "house": public_house(house_row(house_id), include_private=True)})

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
        for key in ADMIN_SETTING_KEYS:
            if key not in incoming:
                continue
            value = incoming[key]
            if key in NOTIFY_KEYS:
                value = "1" if setting_enabled(value) or value in {True, 1, "1", "true", "on"} else "0"
            set_setting(key, value)
        db().commit()
        return jsonify({"ok": True, "settings": admin_settings_payload()})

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
        return jsonify({"ok": True})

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

    return app


app = create_app()


if __name__ == "__main__":
    port = int(os.environ.get("PORT") or "5010")
    app.run(host="0.0.0.0", port=port, debug=os.environ.get("FLASK_DEBUG") == "1")
