"""Local listing-image cache helpers: magic-byte validation, optimization, and URL hashing."""
from __future__ import annotations

import hashlib
import io
import logging
from pathlib import Path

LOG = logging.getLogger("openporch")

MAX_IMAGE_EDGE = 1920
JPEG_QUALITY = 82
THUMB_MIN_WIDTH = 80
THUMB_MAX_WIDTH = 1600
THUMB_DEFAULT_WIDTH = 600
THUMB_WEBP_QUALITY = 72
THUMB_JPEG_QUALITY = 74
LOCAL_UPLOAD_PREFIXES = ("/api/uploads/", "/uploads/")
IMAGE_MIME_EXT = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
GENERIC_BINARY_TYPES = {
    "",
    "application/octet-stream",
    "binary/octet-stream",
    "application/binary",
    "application/x-download",
}


def sniff_image(data):
    payload = data or b""
    if payload.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg"
    if payload.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png"
    if payload.startswith(b"GIF87a") or payload.startswith(b"GIF89a"):
        return "image/gif", ".gif"
    if len(payload) >= 12 and payload[:4] == b"RIFF" and payload[8:12] == b"WEBP":
        return "image/webp", ".webp"
    return None, None


def url_hash(url):
    return hashlib.sha256(str(url or "").strip().encode("utf-8")).hexdigest()


def content_hash(data):
    return hashlib.sha256(data or b"").hexdigest()


def is_local_upload_url(value):
    text = str(value or "").strip()
    return any(text.startswith(prefix) for prefix in LOCAL_UPLOAD_PREFIXES)


def content_type_allows_image(content_type):
    guessed = (content_type or "").split(";")[0].strip().lower()
    if guessed in GENERIC_BINARY_TYPES:
        return True
    if guessed in IMAGE_MIME_EXT:
        return True
    return guessed.startswith("image/")


def verify_image_bytes(data):
    mime, ext = sniff_image(data)
    if not mime:
        return None, None
    try:
        from PIL import Image as PILImage
    except ImportError:
        return mime, ext
    try:
        with PILImage.open(io.BytesIO(data)) as image:
            image.load()
            fmt = (image.format or "").upper()
    except Exception:
        # Magic bytes already identified a real image type. Some tiny fixtures
        # and truncated-but-valid CDN payloads still fail a strict Pillow load.
        return mime, ext
    mapped = {
        "JPEG": ("image/jpeg", ".jpg"),
        "JPG": ("image/jpeg", ".jpg"),
        "PNG": ("image/png", ".png"),
        "GIF": ("image/gif", ".gif"),
        "WEBP": ("image/webp", ".webp"),
    }.get(fmt)
    return mapped or (mime, ext)


def optimize_image_bytes(data, mime=""):
    verified_mime, verified_ext = verify_image_bytes(data)
    if not verified_mime:
        return None, None, None
    mime = verified_mime
    ext = verified_ext
    try:
        from PIL import Image as PILImage
        from PIL import ImageOps
    except ImportError:
        return data, mime, ext
    try:
        with PILImage.open(io.BytesIO(data)) as image:
            image = ImageOps.exif_transpose(image) or image
            width, height = image.size
            longest = max(width, height)
            if longest > MAX_IMAGE_EDGE:
                image.thumbnail((MAX_IMAGE_EDGE, MAX_IMAGE_EDGE))
            output = io.BytesIO()
            save_mime = mime
            save_ext = ext
            if mime == "image/jpeg" or (mime != "image/gif" and longest > MAX_IMAGE_EDGE):
                if image.mode not in {"RGB", "L"}:
                    image = image.convert("RGB")
                image.save(output, format="JPEG", quality=JPEG_QUALITY, optimize=True)
                save_mime, save_ext = "image/jpeg", ".jpg"
            elif mime == "image/png":
                image.save(output, format="PNG", optimize=True)
            elif mime == "image/webp":
                image.save(output, format="WEBP", quality=JPEG_QUALITY, method=4)
            elif mime == "image/gif":
                return data, mime, ext
            else:
                return data, mime, ext
            optimized = output.getvalue()
            if optimized and len(optimized) < len(data):
                return optimized, save_mime, save_ext
            if longest > MAX_IMAGE_EDGE and optimized:
                return optimized, save_mime, save_ext
            return data, mime, ext
    except Exception:
        LOG.info("image optimize skipped; storing original bytes")
        return data, mime, ext


def cache_filename(digest, ext):
    safe_ext = ext if ext in {".jpg", ".png", ".webp", ".gif"} else ".jpg"
    return f"{digest[:40]}{safe_ext}"


def parse_thumb_width(value):
    try:
        width = int(str(value or "").strip())
    except (TypeError, ValueError):
        return None
    if width <= 0:
        return None
    return max(THUMB_MIN_WIDTH, min(THUMB_MAX_WIDTH, width))


def thumb_dirname():
    return "thumbs"


def thumb_filename(original_name, width, ext):
    stem = Path(original_name).stem
    safe_ext = ext if ext in {".jpg", ".webp"} else ".jpg"
    return f"{stem}_w{int(width)}{safe_ext}"


def make_thumbnail_bytes(data, width):
    try:
        from PIL import Image as PILImage
        from PIL import ImageOps
    except ImportError:
        return None, None, None
    try:
        with PILImage.open(io.BytesIO(data)) as image:
            image = ImageOps.exif_transpose(image) or image
            src_w, src_h = image.size
            if src_w <= 0 or src_h <= 0:
                return None, None, None
            if src_w <= width:
                return None, None, None
            target_h = max(1, round(src_h * (width / float(src_w))))
            image = image.resize((width, target_h), PILImage.Resampling.LANCZOS)
            output = io.BytesIO()
            if image.mode not in {"RGB", "L"}:
                image = image.convert("RGB")
            try:
                image.save(output, format="WEBP", quality=THUMB_WEBP_QUALITY, method=4)
                payload = output.getvalue()
                if payload:
                    return payload, "image/webp", ".webp"
            except Exception:
                output = io.BytesIO()
            image.save(output, format="JPEG", quality=THUMB_JPEG_QUALITY, optimize=True)
            payload = output.getvalue()
            if payload:
                return payload, "image/jpeg", ".jpg"
    except Exception:
        LOG.info("thumbnail generation skipped")
    return None, None, None


def ensure_thumbnail(upload_dir, filename, width):
    source = Path(upload_dir) / filename
    if not source.is_file():
        return None, None
    parsed_width = parse_thumb_width(width)
    if not parsed_width:
        return source, None
    try:
        data = source.read_bytes()
    except OSError:
        return source, None
    thumb_dir = Path(upload_dir) / thumb_dirname()
    for ext, mime in ((".webp", "image/webp"), (".jpg", "image/jpeg")):
        cached = thumb_dir / thumb_filename(filename, parsed_width, ext)
        if cached.is_file() and cached.stat().st_size > 0:
            return cached, mime
    payload, mime, ext = make_thumbnail_bytes(data, parsed_width)
    if not payload or not mime or not ext:
        return source, None
    try:
        thumb_dir.mkdir(parents=True, exist_ok=True)
        dest = thumb_dir / thumb_filename(filename, parsed_width, ext)
        tmp = dest.with_suffix(dest.suffix + ".tmp")
        tmp.write_bytes(payload)
        tmp.replace(dest)
        return dest, mime
    except OSError:
        LOG.info("thumbnail cache write skipped")
        return source, None


def write_cached_bytes(upload_dir, data, mime, ext):
    digest = content_hash(data)
    filename = cache_filename(digest, ext)
    dest = Path(upload_dir) / filename
    if not dest.exists():
        tmp = dest.with_suffix(dest.suffix + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(dest)
    return {
        "filename": filename,
        "url": f"/api/uploads/{filename}",
        "content_type": mime,
        "content_hash": digest,
        "bytes": len(data),
    }
