"""Helpers for Incoming Push ingest: paste URL normalization, SSRF checks, and payload decoding."""
from __future__ import annotations

import base64
import ipaddress
import json
import socket
from urllib.parse import unquote, urlparse, urlunparse

MAX_PUSH_BYTES = 2 * 1024 * 1024
PUSH_FETCH_TIMEOUT = 12
PUSH_SOURCE_TYPES = ("ai_webhook", "public_url", "prompt_link")
PUSH_STATUSES = ("pending", "accepted", "rejected")
BLOCKED_HOSTS = {
    "localhost",
    "localhost.localdomain",
    "metadata",
    "metadata.google.internal",
    "metadata.goog",
    "instance-data",
}
FORMAT_HELP = (
    "Send a Florida or California rental .txt report as text/plain, or JSON "
    '{"report_text": "...", "source_label": "ChatGPT / Grok / ..."}. '
    'JSON may also use "text" or "content", or a direct "houses" array. '
    "The report must include ===BEGIN_CALIFORNIA_RENTAL_REPORT=== and at least one "
    "---PROPERTY_START [N]--- block, or valid house JSON with at least one address."
)


def tokens_match(given, expected):
    import hmac

    left = str(given or "")
    right = str(expected or "")
    if not left or not right:
        return False
    if len(left) != len(right):
        hmac.compare_digest(right, right)
        return False
    return hmac.compare_digest(left, right)


def _host_key(hostname):
    return str(hostname or "").strip().lower().rstrip(".")


def is_blocked_ip(value):
    try:
        parsed = ipaddress.ip_address(value)
    except ValueError:
        return True
    if parsed.version == 6 and parsed.ipv4_mapped is not None:
        parsed = parsed.ipv4_mapped
    return bool(
        parsed.is_private
        or parsed.is_loopback
        or parsed.is_link_local
        or parsed.is_reserved
        or parsed.is_multicast
        or parsed.is_unspecified
        or (parsed.version == 6 and parsed.is_site_local)
        or str(parsed) in {"169.254.169.254", "fd00:ec2::254"}
    )


def resolve_host_ips(hostname):
    host = _host_key(hostname)
    if not host:
        raise ValueError("That URL is missing a host.")
    try:
        ipaddress.ip_address(host)
        return [host]
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise ValueError("Could not resolve that public URL host.") from exc
    ips = []
    seen = set()
    for info in infos:
        address = info[4][0]
        if address in seen:
            continue
        seen.add(address)
        ips.append(address)
    if not ips:
        raise ValueError("Could not resolve that public URL host.")
    return ips


def assert_safe_fetch_url(url):
    raw = str(url or "").strip()
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("Only public http(s) URLs can be fetched.")
    if parsed.username or parsed.password:
        raise ValueError("URLs with embedded credentials are not allowed.")
    host = _host_key(parsed.hostname)
    if not host:
        raise ValueError("That URL is missing a host.")
    if host in BLOCKED_HOSTS or host.endswith(".localhost") or host.endswith(".local") or host.endswith(".internal"):
        raise ValueError("Local, private, and metadata URLs cannot be fetched.")
    for ip in resolve_host_ips(host):
        if is_blocked_ip(ip):
            raise ValueError("Local, private, link-local, and metadata IPs cannot be fetched.")
    return raw


def normalize_public_paste_url(url):
    raw = str(url or "").strip()
    parsed = urlparse(raw)
    host = _host_key(parsed.hostname)
    path = parsed.path or "/"
    parts = [item for item in path.split("/") if item]

    if host in {"pastebin.com", "www.pastebin.com"} and parts:
        if parts[0] != "raw" and parts[0] not in {"u", "archive", "login", "signup", "doc", "faq"}:
            paste_id = parts[0]
            return urlunparse(("https", "pastebin.com", f"/raw/{paste_id}", "", "", ""))

    if host in {"gist.github.com", "www.gist.github.com"} and parts:
        if len(parts) >= 2:
            user, gist_id = parts[0], parts[1]
            return urlunparse(("https", "gist.githubusercontent.com", f"/{user}/{gist_id}/raw", "", "", ""))
        if len(parts) == 1:
            return urlunparse(("https", "gist.githubusercontent.com", f"/{parts[0]}/raw", "", "", ""))

    if host in {"dpaste.org", "www.dpaste.org", "dpaste.com", "www.dpaste.com"} and parts:
        if parts[-1] != "raw":
            cleaned = "/" + "/".join(parts) + "/raw"
            netloc = "dpaste.org" if "dpaste.org" in host else "dpaste.com"
            return urlunparse(("https", netloc, cleaned, "", "", ""))

    return raw


def decode_push_link_payload(raw):
    text = unquote(str(raw or "").strip())
    if not text:
        raise ValueError("The push link is empty.")
    padded = text + ("=" * (-len(text) % 4))
    decoded = ""
    for decoder in (base64.urlsafe_b64decode, base64.b64decode):
        try:
            decoded = decoder(padded.encode("ascii")).decode("utf-8")
            break
        except Exception:
            decoded = ""
    candidate = decoded or text
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError:
        parsed = None
    if isinstance(parsed, dict):
        return parsed
    if isinstance(parsed, list):
        return {"houses": parsed}
    return {"report_text": candidate}


def extract_report_text(payload):
    if not isinstance(payload, dict):
        return ""
    for key in ("report_text", "text", "content", "report", "raw_text"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value
        if isinstance(value, (dict, list)):
            return json.dumps(value)
    return ""


def source_label_from(payload, fallback=""):
    if isinstance(payload, dict):
        for key in ("source_label", "source", "ai", "label"):
            value = str(payload.get(key) or "").strip()
            if value:
                return value[:120]
    return str(fallback or "").strip()[:120]


def source_url_from(payload, fallback=""):
    if isinstance(payload, dict):
        value = str(payload.get("source_url") or payload.get("url") or "").strip()
        if value:
            return value[:500]
    return str(fallback or "").strip()[:500]
