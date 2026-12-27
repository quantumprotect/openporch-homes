"""Endpoint tests for the Openporch Homes API."""
from __future__ import annotations

import io
import json
import os
import re
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from app import create_app, parse_json_payload, sniff_image
from rental_report import (
    parse_rent_comparisons,
    parse_rental_report,
    sanitize_renter_facing_text,
    select_single_source_image_urls,
)
from price_review import (
    apply_auto_price_review,
    auto_price_review_amounts,
    auto_price_review_floor_amounts,
    pick_auto_price_review_amount,
    pick_auto_price_review_floor_amount,
)
from duplicates import (
    fingerprints_match,
    house_fingerprint,
    normalize_address_text,
)


TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x00\x03\x00\x01\x00\x05\xfe\xd4\xef\x00\x00\x00\x00IEND\xaeB`\x82"
)


class FakeResponse:
    def __init__(self, payload, content_type="application/json", status=200):
        if isinstance(payload, (dict, list)):
            self._data = json.dumps(payload).encode("utf-8")
        elif isinstance(payload, str):
            self._data = payload.encode("utf-8")
        else:
            self._data = payload
        self.headers = {"Content-Type": content_type}
        self.status = status

    def read(self, n=-1):
        if n is None or n < 0:
            return self._data
        return self._data[:n]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def gemini_body(listing):
    return {
        "candidates": [
            {"content": {"parts": [{"text": json.dumps(listing)}]}}
        ]
    }


def _public_getaddrinfo(host, port, *args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", port or 0))]


class PacificCrestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._dns = patch("push_ingest.socket.getaddrinfo", side_effect=_public_getaddrinfo)
        self._dns.start()
        root = Path(self.tmp.name)
        self.app = create_app(
            {
                "TESTING": True,
                "DATA_DIR": root / "data",
                "UPLOAD_DIR": root / "uploads",
                "DATABASE": root / "data" / "pcr.db",
                "SECRET_KEY": "test-secret-key",
                "ADMIN_PASSWORD": "test-admin-password",
                "GEMINI_API_KEY": "test-gemini-key",
                "GEMINI_PACE_SECONDS": 0,
            }
        )
        Path(self.app.config["DATA_DIR"]).mkdir(parents=True, exist_ok=True)
        Path(self.app.config["UPLOAD_DIR"]).mkdir(parents=True, exist_ok=True)
        self.client = self.app.test_client()

    def tearDown(self):
        self._dns.stop()
        self.tmp.cleanup()

    def login(self):
        res = self.client.post("/api/admin/login", json={"password": "test-admin-password"})
        self.assertEqual(res.status_code, 200)
        return res.get_json()["token"]

    def auth(self, token):
        return {"Authorization": f"Bearer {token}"}

    def test_health_and_default_settings(self):
        health = self.client.get("/api/health")
        self.assertEqual(health.status_code, 200)
        self.assertTrue(health.get_json()["ok"])
        settings = self.client.get("/api/settings").get_json()["settings"]
        self.assertEqual(settings["brand_name"], "Openporch Homes")
        self.assertEqual(settings["email"], "hello@openporchhomes.com")
        self.assertIn("Florida", settings["hero_headline"])
        self.assertIn("California", settings["hero_headline"])
        self.assertEqual(settings["phone"], "(442) 439-3098")
        self.assertEqual(
            settings["office_address"],
            "Carmel-by-the-Sea, CA 93921 (Online Leasing Office — By Appointment)",
        )
        self.assertEqual(settings["signup_verification_mode"], "robot")
        self.assertEqual(settings["website_theme"], "default")
        self.assertEqual(settings["holiday_promo_banner"], "1")
        self.assertNotIn("discord_webhook_url", settings)
        self.assertNotIn("admin_password_hash", settings)
        self.assertNotIn("ai_push_token", settings)
        self.assertNotIn("ai_push_enabled", settings)
        site = self.client.get("/api/site-settings").get_json()["settings"]
        self.assertEqual(site["website_theme"], "default")
        self.assertEqual(site["holiday_promo_banner"], "1")

    def test_admin_login_and_protected_routes(self):
        bad = self.client.post("/api/admin/login", json={"password": "wrong"})
        self.assertEqual(bad.status_code, 401)
        token = self.login()
        stats = self.client.get("/api/admin/stats", headers=self.auth(token))
        self.assertEqual(stats.status_code, 200)
        denied = self.client.get("/api/admin/stats")
        self.assertEqual(denied.status_code, 401)
        forged = self.client.get("/api/admin/stats", headers={"Authorization": "Bearer 1.deadbeef"})
        self.assertEqual(forged.status_code, 401)

    def test_settings_update_reflects_publicly(self):
        token = self.login()
        res = self.client.put(
            "/api/admin/settings",
            headers=self.auth(token),
            json={"brand_name": "Openporch Homes", "phone": "415-555-0100", "email": "hello@openporchhomes.com"},
        )
        self.assertEqual(res.status_code, 200)
        public = self.client.get("/api/settings").get_json()["settings"]
        self.assertEqual(public["phone"], "415-555-0100")
        self.assertEqual(public["email"], "hello@openporchhomes.com")

    def test_website_theme_and_holiday_promo_banner_settings(self):
        public = self.client.get("/api/site-settings").get_json()["settings"]
        self.assertEqual(public["website_theme"], "default")
        self.assertEqual(public["holiday_promo_banner"], "1")

        denied = self.client.put("/api/admin/site-settings", json={"website_theme": "christmas"})
        self.assertEqual(denied.status_code, 401)

        token = self.login()
        invalid = self.client.put(
            "/api/admin/settings",
            headers=self.auth(token),
            json={"website_theme": "halloween"},
        )
        self.assertEqual(invalid.status_code, 400)
        self.assertIn("website_theme", invalid.get_json()["error"])
        still_default = self.client.get("/api/site-settings").get_json()["settings"]
        self.assertEqual(still_default["website_theme"], "default")

        christmas = self.client.put(
            "/api/admin/site-settings",
            headers=self.auth(token),
            json={"website_theme": "christmas"},
        )
        self.assertEqual(christmas.status_code, 200)
        self.assertEqual(christmas.get_json()["settings"]["website_theme"], "christmas")
        self.assertEqual(self.client.get("/api/settings").get_json()["settings"]["website_theme"], "christmas")
        self.assertEqual(self.client.get("/api/site-settings").get_json()["settings"]["website_theme"], "christmas")

        banner_off = self.client.post(
            "/api/admin/site-settings",
            headers=self.auth(token),
            json={"holiday_promo_banner": "0"},
        )
        self.assertEqual(banner_off.status_code, 200)
        self.assertEqual(banner_off.get_json()["settings"]["holiday_promo_banner"], "0")
        self.assertEqual(self.client.get("/api/settings").get_json()["settings"]["holiday_promo_banner"], "0")
        self.assertEqual(self.client.get("/api/site-settings").get_json()["settings"]["website_theme"], "christmas")

        restored = self.client.put(
            "/api/admin/settings",
            headers=self.auth(token),
            json={"website_theme": "default", "holiday_promo_banner": True},
        )
        self.assertEqual(restored.status_code, 200)
        public = self.client.get("/api/site-settings").get_json()["settings"]
        self.assertEqual(public["website_theme"], "default")
        self.assertEqual(public["holiday_promo_banner"], "1")
        admin = self.client.get("/api/admin/settings", headers=self.auth(token)).get_json()["settings"]
        self.assertEqual(admin["website_theme"], "default")
        self.assertEqual(admin["holiday_promo_banner"], "1")

    def test_manual_house_pending_not_public_until_approved(self):
        token = self.login()
        created = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={
                "title": "Oakland bungalow",
                "address": "123 Piedmont Ave",
                "city": "Oakland",
                "zip_code": "94611",
                "rent_price": 3200,
                "beds": 2,
                "baths": 1,
                "property_type": "House",
                "pet_policy": "Cats allowed",
                "status": "pending",
            },
        )
        self.assertEqual(created.status_code, 201)
        house_id = created.get_json()["house"]["id"]
        self.assertEqual(created.get_json()["house"]["lease_term"], "1 year")
        public = self.client.get("/api/houses").get_json()
        self.assertEqual(public["count"], 0)
        pending = self.client.get("/api/admin/houses?status=pending", headers=self.auth(token)).get_json()
        self.assertEqual(pending["count"], 1)

        approve = self.client.post(
            f"/api/admin/houses/{house_id}/approve",
            headers=self.auth(token),
            json={"publish": True},
        )
        self.assertEqual(approve.status_code, 200)
        listed = self.client.get("/api/houses").get_json()
        self.assertEqual(listed["count"], 1)
        self.assertEqual(listed["houses"][0]["city"], "Oakland")

        detail = self.client.get(f"/api/houses/{house_id}")
        self.assertEqual(detail.status_code, 200)

        self.client.post(
            f"/api/admin/houses/{house_id}/status",
            headers=self.auth(token),
            json={"status": "delisted"},
        )
        self.assertEqual(self.client.get("/api/houses").get_json()["count"], 0)
        hidden = self.client.get(f"/api/houses/{house_id}")
        self.assertEqual(hidden.status_code, 404)

    def test_public_filters(self):
        token = self.login()
        houses = [
            {"title": "SF studio", "address": "1 Market St", "city": "San Francisco", "zip_code": "94105", "rent_price": 2800, "beds": 0, "baths": 1, "property_type": "Apartment", "pet_policy": "No pets", "virtual_tour_url": ""},
            {"title": "San Jose house", "address": "88 Willow St", "city": "San Jose", "neighborhood": "Willow Glen", "zip_code": "95125", "rent_price": 4200, "beds": 3, "baths": 2, "property_type": "House", "pet_policy": "Dogs welcome", "virtual_tour_url": "https://example.com/tour"},
        ]
        ids = []
        for item in houses:
            created = self.client.post("/api/admin/houses", headers=self.auth(token), json={**item, "status": "delisted"})
            house_id = created.get_json()["house"]["id"]
            ids.append(house_id)
            self.client.post(
                f"/api/admin/houses/{house_id}/status",
                headers=self.auth(token),
                json={"status": "public"},
            )
        search = self.client.get("/api/houses?q=willow").get_json()
        self.assertEqual(search["count"], 1)
        pets = self.client.get("/api/houses?pet_friendly=true").get_json()
        self.assertEqual(pets["count"], 1)
        rent = self.client.get("/api/houses?min_rent=3000&beds=3").get_json()
        self.assertEqual(rent["count"], 1)
        tour = self.client.get("/api/houses?has_virtual_tour=1").get_json()
        self.assertEqual(tour["count"], 1)
        sort = self.client.get("/api/houses?sort=rent_asc").get_json()["houses"]
        self.assertEqual(sort[0]["rent_price"], 2800)

    def test_edit_delete_and_discard_cleans_photos(self):
        token = self.login()
        created = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={"title": "Temp", "address": "9 Test St", "city": "Fresno", "status": "pending"},
        )
        house_id = created.get_json()["house"]["id"]
        upload = self.client.post(
            f"/api/admin/houses/{house_id}/photos",
            headers=self.auth(token),
            data={"photo": (io.BytesIO(TINY_PNG), "room.png")},
            content_type="multipart/form-data",
        )
        self.assertEqual(upload.status_code, 200)
        photos = upload.get_json()["house"]["photos"]
        self.assertEqual(len(photos), 1)
        filename = photos[0]["filename"]
        self.assertTrue((Path(self.app.config["UPLOAD_DIR"]) / filename).exists())
        served = self.client.get(photos[0]["url"])
        self.assertEqual(served.status_code, 200)

        edited = self.client.put(
            f"/api/admin/houses/{house_id}",
            headers=self.auth(token),
            json={"title": "Temp edited", "rent_price": 1900, "amenities": ["Yard", "Laundry"]},
        )
        self.assertEqual(edited.get_json()["house"]["title"], "Temp edited")
        self.assertEqual(edited.get_json()["house"]["amenities"], ["Yard", "Laundry"])

        discarded = self.client.post(f"/api/admin/houses/{house_id}/discard", headers=self.auth(token))
        self.assertEqual(discarded.status_code, 200)
        self.assertFalse((Path(self.app.config["UPLOAD_DIR"]) / filename).exists())
        missing = self.client.get(f"/api/admin/houses/{house_id}", headers=self.auth(token))
        self.assertEqual(missing.status_code, 404)

    def test_photo_url_download_reorder_and_delete(self):
        token = self.login()
        created = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={"title": "Photos", "address": "2 Photo Ln", "city": "San Diego", "status": "delisted"},
        )
        house_id = created.get_json()["house"]["id"]

        def fake_urlopen(req, timeout=10):
            return FakeResponse(TINY_PNG, content_type="image/png")

        with patch("app.urlopen", side_effect=fake_urlopen):
            first = self.client.post(
                f"/api/admin/houses/{house_id}/photos",
                headers=self.auth(token),
                json={"url": "https://example.com/a.png"},
            )
            second = self.client.post(
                f"/api/admin/houses/{house_id}/photos",
                headers=self.auth(token),
                json={"url": "https://example.com/b.png"},
            )
        self.assertEqual(first.status_code, 200)
        photos = second.get_json()["house"]["photos"]
        self.assertEqual(len(photos), 2)
        order = [photos[1]["id"], photos[0]["id"]]
        reordered = self.client.put(
            f"/api/admin/houses/{house_id}/photos",
            headers=self.auth(token),
            json={"order": order, "cover_id": photos[1]["id"]},
        )
        next_photos = reordered.get_json()["house"]["photos"]
        self.assertEqual(next_photos[0]["id"], photos[1]["id"])
        self.assertTrue(next_photos[0]["cover"])
        deleted = self.client.delete(
            f"/api/admin/houses/{house_id}/photos/{next_photos[0]['id']}",
            headers=self.auth(token),
        )
        remaining = deleted.get_json()["house"]["photos"]
        self.assertEqual(len(remaining), 1)
        self.assertTrue(remaining[0]["cover"])
        self.assertEqual(deleted.get_json()["house"]["cover_url"], remaining[0]["url"])

    def test_photo_add_reorder_cover_and_public_gallery_order(self):
        token = self.login()
        created = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={"title": "Gallery house", "address": "4 Photo Ave", "city": "Oakland", "status": "delisted"},
        )
        house_id = created.get_json()["house"]["id"]

        upload = self.client.post(
            f"/api/admin/houses/{house_id}/photos",
            headers=self.auth(token),
            data={
                "photos": [
                    (io.BytesIO(TINY_PNG), "one.png"),
                    (io.BytesIO(TINY_PNG), "two.png"),
                ]
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(upload.status_code, 200, upload.get_json())
        photos = upload.get_json()["house"]["photos"]
        self.assertEqual(len(photos), 2)
        self.assertTrue(photos[0]["cover"])

        def fake_urlopen(req, timeout=10):
            return FakeResponse(TINY_PNG, content_type="image/png")

        with patch("app.urlopen", side_effect=fake_urlopen):
            added = self.client.post(
                f"/api/admin/houses/{house_id}/photos",
                headers=self.auth(token),
                json={"photo_urls": ["https://example.com/c.png", "https://example.com/d.png"]},
            )
        self.assertEqual(added.status_code, 200, added.get_json())
        photos = added.get_json()["house"]["photos"]
        self.assertEqual(len(photos), 4)
        self.assertEqual(added.get_json()["photos_downloaded"], 2)

        moved = self.client.put(
            f"/api/admin/houses/{house_id}/photos",
            headers=self.auth(token),
            json={"order": [photos[2]["id"], photos[0]["id"], photos[1]["id"], photos[3]["id"]]},
        )
        ordered = moved.get_json()["house"]["photos"]
        self.assertEqual([item["id"] for item in ordered], [photos[2]["id"], photos[0]["id"], photos[1]["id"], photos[3]["id"]])
        self.assertTrue(ordered[0]["cover"])
        self.assertEqual(moved.get_json()["house"]["cover_url"], ordered[0]["url"])

        covered = self.client.put(
            f"/api/admin/houses/{house_id}/photos",
            headers=self.auth(token),
            json={"cover_id": ordered[2]["id"]},
        )
        covered_photos = covered.get_json()["house"]["photos"]
        self.assertEqual(covered_photos[0]["id"], ordered[2]["id"])
        self.assertTrue(covered_photos[0]["cover"])
        self.assertFalse(any(item["cover"] for item in covered_photos[1:]))

        removed = self.client.delete(
            f"/api/admin/houses/{house_id}/photos/{covered_photos[0]['id']}",
            headers=self.auth(token),
        )
        remaining = removed.get_json()["house"]["photos"]
        self.assertEqual(len(remaining), 3)
        self.assertTrue(remaining[0]["cover"])
        self.assertEqual(removed.get_json()["house"]["cover_url"], remaining[0]["url"])

        self.client.post(
            f"/api/admin/houses/{house_id}/status",
            headers=self.auth(token),
            json={"status": "public"},
        )
        public = self.client.get("/api/houses/" + house_id).get_json()["house"]
        self.assertEqual([item["id"] for item in public["photos"]], [item["id"] for item in remaining])
        self.assertEqual(public["cover_url"], remaining[0]["url"])
        self.assertTrue(public["photos"][0]["cover"])

    def _listing(self, address="100 Main St, Sacramento, CA"):
        return {
            "title": "Sacramento rental",
            "address": address,
            "city": "Sacramento",
            "state": "CA",
            "zip_code": "95814",
            "neighborhood": "Midtown",
            "rent_price": 2400,
            "deposit": 2400,
            "beds": 2,
            "baths": 1,
            "sqft": 900,
            "property_type": "Apartment",
            "year_built": 1998,
            "available_date": "2026-02-01",
            "pet_policy": "Cats allowed",
            "parking": "Street",
            "lease_term": "12 months",
            "description": "Bright Midtown apartment.",
            "amenities": ["Laundry", "Dishwasher"],
            "zillow_url": "https://www.zillow.com/example",
            "virtual_tour_url": "",
            "photo_urls": ["https://example.com/home.png", "https://blocked.example/nope.png"],
            "ai_notes": "Matched a public listing.",
        }

    def test_gemini_single_lookup_downloads_photos(self):
        token = self.login()
        listing = self._listing()

        def fake_urlopen(req, timeout=10):
            url = req.full_url if hasattr(req, "full_url") else req.get_full_url()
            if "generativelanguage.googleapis.com" in url:
                self.assertEqual(req.headers.get("X-goog-api-key") or req.headers.get("x-goog-api-key"), "test-gemini-key")
                body = json.loads(req.data.decode("utf-8"))
                self.assertEqual(body["tools"], [{"google_search": {}}])
                return FakeResponse(gemini_body(listing))
            if "home.png" in url:
                return FakeResponse(TINY_PNG, content_type="image/png")
            raise OSError("blocked")

        with patch("app.urlopen", side_effect=fake_urlopen):
            res = self.client.post(
                "/api/admin/lookup",
                headers=self.auth(token),
                json={"address": "100 Main St, Sacramento, CA"},
            )
        self.assertEqual(res.status_code, 201)
        payload = res.get_json()
        self.assertEqual(payload["house"]["status"], "pending")
        self.assertEqual(payload["photos_downloaded"], 1)
        self.assertEqual(payload["house"]["photo_urls"], ["https://example.com/home.png"])
        self.assertEqual(self.client.get("/api/houses").get_json()["count"], 0)

    def test_gemini_grounding_400_falls_back_without_tools(self):
        token = self.login()
        listing = self._listing("200 Capitol Mall, Sacramento, CA")
        listing["photo_urls"] = []
        calls = {"n": 0}

        def fake_urlopen(req, timeout=10):
            from urllib.error import HTTPError

            calls["n"] += 1
            body = json.loads(req.data.decode("utf-8"))
            if "tools" in body:
                raise HTTPError(req.full_url, 400, "bad request", hdrs=None, fp=io.BytesIO(b'{"error":"tools"}'))
            return FakeResponse(gemini_body(listing))

        with patch("app.urlopen", side_effect=fake_urlopen):
            res = self.client.post(
                "/api/admin/lookup",
                headers=self.auth(token),
                json={"address": "200 Capitol Mall, Sacramento, CA"},
            )
        self.assertEqual(res.status_code, 201)
        self.assertGreaterEqual(calls["n"], 2)
        self.assertEqual(res.get_json()["house"]["city"], "Sacramento")

    def test_gemini_batch_lookup(self):
        token = self.login()

        def fake_urlopen(req, timeout=10):
            url = req.full_url if hasattr(req, "full_url") else ""
            if "generativelanguage.googleapis.com" in url:
                prompt = json.loads(req.data.decode("utf-8"))["contents"][0]["parts"][0]["text"]
                if "FAIL THIS" in prompt:
                    return FakeResponse({"candidates": []})
                address = "10 First St, Oakland, CA" if "First" in prompt else "20 Second St, Berkeley, CA"
                listing = self._listing(address)
                listing["city"] = "Oakland" if "Oakland" in address else "Berkeley"
                listing["photo_urls"] = []
                fenced = "```json\n" + json.dumps(listing) + "\n```"
                return FakeResponse({"candidates": [{"content": {"parts": [{"text": fenced}]}}]})
            raise OSError("unexpected")

        with patch("app.urlopen", side_effect=fake_urlopen):
            res = self.client.post(
                "/api/admin/lookup-batch",
                headers=self.auth(token),
                json={"addresses": ["10 First St, Oakland, CA", "FAIL THIS ADDRESS", "20 Second St, Berkeley, CA"]},
            )
        self.assertEqual(res.status_code, 200)
        payload = res.get_json()
        self.assertEqual(payload["succeeded"], 2)
        self.assertEqual(payload["failed"], 1)
        pending = self.client.get("/api/admin/houses?status=pending", headers=self.auth(token)).get_json()
        self.assertEqual(pending["count"], 2)

    def test_applications_flow(self):
        token = self.login()
        created = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={"title": "Apply house", "address": "5 Apply Rd", "city": "Irvine", "status": "delisted"},
        )
        house_id = created.get_json()["house"]["id"]
        self.client.post(
            f"/api/admin/houses/{house_id}/status",
            headers=self.auth(token),
            json={"status": "public"},
        )
        bad = self.client.post("/api/applications", json={"full_name": "Ada"})
        self.assertEqual(bad.status_code, 400)
        submitted = self.client.post(
            "/api/applications",
            json=self._default_application_answers(
                first_name="Ada",
                last_name="Lovelace",
                email="ada@example.com",
                phone="949-555-0100",
                house_id=house_id,
                move_in_date="2026-03-01",
            ),
        )
        self.assertEqual(submitted.status_code, 201)
        reference = submitted.get_json()["reference_id"]
        self.assertTrue(reference.startswith("OPH-"))
        apps = self.client.get("/api/admin/applications?status=new", headers=self.auth(token)).get_json()
        self.assertEqual(len(apps["applications"]), 1)
        app_id = apps["applications"][0]["id"]
        updated = self.client.put(
            f"/api/admin/applications/{app_id}",
            headers=self.auth(token),
            json={"status": "reviewing", "admin_notes": "Called applicant"},
        )
        self.assertEqual(updated.get_json()["application"]["status"], "reviewing")
        deleted = self.client.delete(f"/api/admin/applications/{app_id}", headers=self.auth(token))
        self.assertEqual(deleted.status_code, 200)

    def test_chat_flow(self):
        token = self.login()
        created = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={"title": "Chat house", "address": "7 Chat Ave", "city": "Pasadena", "status": "delisted"},
        )
        house_id = created.get_json()["house"]["id"]
        self.client.post(
            f"/api/admin/houses/{house_id}/status",
            headers=self.auth(token),
            json={"status": "public"},
        )
        started = self.client.post(
            "/api/chat/threads",
            json={"name": "Sam", "email": "sam@example.com", "house_id": house_id, "message": "Is this still available?"},
        )
        self.assertEqual(started.status_code, 201)
        chat_token = started.get_json()["thread"]["token"]
        thread_id = started.get_json()["thread"]["id"]
        stats = self.client.get("/api/admin/stats", headers=self.auth(token)).get_json()
        self.assertGreaterEqual(stats["unread_chats"], 1)

        reply = self.client.post(
            f"/api/admin/chat/threads/{thread_id}/messages",
            headers=self.auth(token),
            json={"message": "Yes, it is available this month."},
        )
        self.assertEqual(reply.status_code, 201)
        poll = self.client.get(f"/api/chat/threads/{chat_token}/messages").get_json()
        senders = [item["sender"] for item in poll["messages"]]
        self.assertEqual(senders, ["applicant", "admin"])

        follow = self.client.post(
            f"/api/chat/threads/{chat_token}/messages",
            json={"message": "Great, I will apply."},
        )
        self.assertEqual(follow.status_code, 201)
        resolved = self.client.put(
            f"/api/admin/chat/threads/{thread_id}",
            headers=self.auth(token),
            json={"status": "resolved"},
        )
        self.assertEqual(resolved.get_json()["thread"]["status"], "resolved")
        gone = self.client.delete(f"/api/admin/chat/threads/{thread_id}", headers=self.auth(token))
        self.assertEqual(gone.status_code, 200)
        missing = self.client.get(f"/api/chat/threads/{chat_token}/messages")
        self.assertEqual(missing.status_code, 404)

    def test_areas_endpoint_uses_live_inventory_only(self):
        empty = self.client.get("/api/houses").get_json()
        self.assertEqual(empty["count"], 0)
        areas = self.client.get("/api/areas").get_json()["areas"]
        self.assertGreaterEqual(len(areas), 15)
        area_ids = {area["id"] for area in areas}
        self.assertTrue({"miami", "orlando", "tampa", "jacksonville", "los-angeles", "san-diego"} <= area_ids)
        self.assertTrue(any(area.get("state") == "FL" for area in areas))
        self.assertTrue(any(area.get("state") == "CA" for area in areas))
        self.assertTrue(all(area["count"] == 0 for area in areas))
        self.assertTrue(all(area.get("image") for area in areas))
        token = self.login()
        created = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={
                "title": "Palm Springs patio home",
                "address": "10 Canyon Rd",
                "city": "Palm Springs",
                "zip_code": "92262",
                "rent_price": 3200,
                "beds": 2,
                "baths": 2,
                "status": "delisted",
            },
        )
        house_id = created.get_json()["house"]["id"]
        self.client.post(
            f"/api/admin/houses/{house_id}/status",
            headers=self.auth(token),
            json={"status": "public"},
        )
        filtered = self.client.get("/api/houses?area=palm-springs").get_json()
        self.assertEqual(filtered["count"], 1)
        self.assertEqual(filtered["houses"][0]["area"], "palm-springs")
        palm = next(area for area in self.client.get("/api/areas").get_json()["areas"] if area["id"] == "palm-springs")
        self.assertEqual(palm["count"], 1)

    def _pending_house(self, token, **fields):
        payload = {
            "title": fields.get("title") or "Pending house",
            "address": fields.get("address") or "1 Review St",
            "city": fields.get("city") or "Oakland",
            "status": "pending",
        }
        created = self.client.post("/api/admin/houses", headers=self.auth(token), json=payload)
        self.assertEqual(created.status_code, 201)
        return created.get_json()["house"]["id"]

    def test_bulk_review_and_bulk_list(self):
        token = self.login()
        pending_ids = [
            self._pending_house(token, title="One", address="1 A St", city="Oakland"),
            self._pending_house(token, title="Two", address="2 B St", city="Berkeley"),
            self._pending_house(token, title="Three", address="3 C St", city="San Jose"),
        ]
        bulk = self.client.post(
            "/api/admin/houses/bulk-approve",
            headers=self.auth(token),
            json={"ids": pending_ids[:2], "publish": False},
        )
        self.assertEqual(bulk.status_code, 200)
        self.assertEqual(bulk.get_json()["count"], 2)
        pending = self.client.get("/api/admin/houses?status=pending", headers=self.auth(token)).get_json()
        self.assertEqual(pending["count"], 1)
        listed = self.client.post(
            "/api/admin/houses/bulk-status",
            headers=self.auth(token),
            json={"ids": pending_ids[:2], "status": "public"},
        )
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.get_json()["count"], 2)
        public = self.client.get("/api/houses").get_json()
        self.assertEqual(public["count"], 2)

    def test_house_view_count_increments(self):
        house_id = self._publish_house()
        first = self.client.post("/api/track/house-view", json={"house_id": house_id})
        second = self.client.post("/api/track/house-view", json={"house_id": house_id})
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.get_json()["view_count"], 2)
        token = self.login()
        admin = self.client.get("/api/admin/houses/" + house_id, headers=self.auth(token)).get_json()["house"]
        self.assertEqual(admin["view_count"], 2)
        public = self.client.get("/api/houses/" + house_id).get_json()["house"]
        self.assertEqual(public["view_count"], 2)

    def test_showcase_falls_back_to_top_viewed_for_private_ip(self):
        token = self.login()
        low = self._publish_house(title="Low views", address="1 Low St", city="Fresno")
        high = self._publish_house(title="High views", address="2 High St", city="Sacramento")
        self.client.post("/api/track/house-view", json={"house_id": high})
        self.client.post("/api/track/house-view", json={"house_id": high})
        self.client.post("/api/track/house-view", json={"house_id": low})
        showcase = self.client.get("/api/houses/showcase").get_json()
        self.assertEqual(showcase["houses"][0]["id"], high)
        self.assertFalse(showcase["location"]["ok"])
        geo = self.client.get("/api/geo").get_json()["location"]
        self.assertFalse(geo["ok"])
        self.assertEqual(geo["reason"], "private_or_unknown")

    def test_showcase_prioritizes_visitor_location_then_views(self):
        near_low = self._publish_house(title="LA quiet", address="1 Main", city="Los Angeles")
        near_high = self._publish_house(title="LA popular", address="2 Main", city="Los Angeles")
        far_high = self._publish_house(title="SD popular", address="3 Main", city="San Diego")
        for _ in range(4):
            self.client.post("/api/track/house-view", json={"house_id": far_high})
        self.client.post("/api/track/house-view", json={"house_id": near_high})

        def fake_urlopen(req, timeout=10):
            url = req.full_url if hasattr(req, "full_url") else ""
            if "ip-api.com" in url:
                return FakeResponse(
                    {
                        "status": "success",
                        "countryCode": "US",
                        "region": "CA",
                        "regionName": "California",
                        "city": "Los Angeles",
                    }
                )
            raise OSError("unexpected")

        with patch("app.urlopen", side_effect=fake_urlopen):
            showcase = self.client.get(
                "/api/houses/showcase",
                headers={"CF-Connecting-IP": "8.8.8.8"},
            ).get_json()
        ids = [house["id"] for house in showcase["houses"]]
        self.assertEqual(ids[0], near_high)
        self.assertEqual(ids[1], near_low)
        self.assertIn(far_high, ids)
        self.assertTrue(showcase["location"]["ok"])
        self.assertEqual(showcase["location"]["city"], "Los Angeles")

    def test_ai_prompt_and_multi_house_import(self):
        token = self.login()
        single = self.client.post(
            "/api/admin/ai-prompt",
            headers=self.auth(token),
            json={"address": "100 Main St, Sacramento, CA"},
        )
        self.assertEqual(single.status_code, 200)
        self.assertEqual(single.get_json()["mode"], "single")
        self.assertEqual(single.get_json()["state"], "CA")
        self.assertIn("100 Main St, Sacramento, CA", single.get_json()["prompt"])
        template = self.client.get("/api/admin/ai-prompt", headers=self.auth(token))
        self.assertEqual(template.status_code, 200)
        self.assertEqual(template.get_json()["mode"], "template")
        self.assertEqual(template.get_json()["state"], "CA")
        self.assertIn("[ADDRESSES_START]", template.get_json()["template"])
        self.assertIn("===BEGIN_CALIFORNIA_RENTAL_REPORT===", template.get_json()["prompt"])
        self.assertIn("typically Zillow", template.get_json()["templates"]["CA"])
        self.assertIn("amh.com", template.get_json()["templates"]["FL"].lower())
        multi = self.client.post(
            "/api/admin/ai-prompt",
            headers=self.auth(token),
            json={"addresses": ["10 First St, Oakland, CA", "20 Second St, Berkeley, CA"]},
        )
        self.assertEqual(multi.get_json()["mode"], "multiple")
        self.assertEqual(multi.get_json()["state"], "CA")
        prompt = multi.get_json()["prompt"]
        self.assertIn("===BEGIN_CALIFORNIA_RENTAL_REPORT===", prompt)
        self.assertIn("[ADDRESSES_START]", prompt)
        self.assertIn("1. 10 First St, Oakland, CA", prompt)
        self.assertIn("2. 20 Second St, Berkeley, CA", prompt)
        self.assertIn("[SECTION_11_SUMMARY_AND_RENTER_NOTES]", prompt)
        self.assertIn("OTHER_SITE_RENT_PRICES", prompt)
        self.assertIn("Zillow", prompt)
        self.assertIn("official rent price", prompt.lower())
        self.assertIn("typically zillow", prompt.lower())
        self.assertNotIn("amh.com", prompt.lower())
        self.assertNotIn("AMH Homes", prompt)
        self.assertIn("2445-E-Copper-Ave-Fresno-CA-93730.txt", prompt)
        self.assertIn("named from the property address", prompt.lower())
        self.assertNotIn("lowest verified monthly rent", prompt.lower())
        self.assertNotIn("lowest source rent is official", prompt.lower())
        self.assertNotIn("JSON array", prompt)
        address_block = prompt.rsplit("[ADDRESSES_START]", 1)[-1]
        self.assertIn("1. 10 First St, Oakland, CA", address_block)
        self.assertIn("2. 20 Second St, Berkeley, CA", address_block)
        self.assertNotIn("<Paste California Address 1 here>", address_block)
        self.assertNotIn("<Paste Florida or California Address 1 here>", address_block)
        self.assertIn("Florida and California", prompt)
        self.assertIn("between `[ADDRESSES_START]` and `[ADDRESSES_END]`", prompt)
        imported = self.client.post(
            "/api/admin/import",
            headers=self.auth(token),
            json={
                "text": json.dumps(
                    [
                        {"title": "Imported A", "address": "10 First St", "city": "Oakland", "rent_price": 2800},
                        {"title": "Imported B", "address": "20 Second St", "city": "Berkeley", "rent_price": 3100},
                    ]
                )
            },
        )
        self.assertEqual(imported.status_code, 201)
        self.assertEqual(imported.get_json()["count"], 2)
        pending = self.client.get("/api/admin/houses?status=pending", headers=self.auth(token)).get_json()
        titles = {house["title"] for house in pending["houses"]}
        self.assertTrue({"Imported A", "Imported B"} <= titles)
        one = self.client.post(
            "/api/admin/import",
            headers=self.auth(token),
            json={"title": "Imported C", "address": "30 Third St", "city": "San Jose"},
        )
        self.assertEqual(one.get_json()["count"], 1)

    def test_json_and_image_helpers(self):
        parsed = parse_json_payload("```json\n{\"city\": \"Napa\"}\n```")
        self.assertEqual(parsed["city"], "Napa")
        mime, ext = sniff_image(TINY_PNG)
        self.assertEqual(mime, "image/png")
        self.assertEqual(ext, ".png")

    def _report_property(self, index, address, city, zip_code, rent="$3,450", extras=None, state="CA"):
        extras = extras or {}
        values = {
            "INPUT_ADDRESS": address,
            "NORMALIZED_ADDRESS": f"{address.split(',')[0]}, {city}, {state} {zip_code}",
            "COUNTY": extras.get("COUNTY", "Sacramento"),
            "LISTING_STATUS": "Active Rental",
            "PRIMARY_LISTING_URL": extras.get("PRIMARY_LISTING_URL", "https://www.zillow.com/example"),
            "SECONDARY_LISTING_URLS": "NONE",
            "DATA_VERIFICATION_DATE": "2026-12-26",
            "SOURCES_USED": "Zillow | Redfin",
            "MONTHLY_RENT_USD": rent,
            "OTHER_SITE_RENT_PRICES": extras.get("OTHER_SITE_RENT_PRICES", "NONE"),
            "ESTIMATED_RENT_USD": extras.get("ESTIMATED_RENT_USD", "N/A"),
            "SECURITY_DEPOSIT_USD": extras.get("SECURITY_DEPOSIT_USD", "$3,450"),
            "APPLICATION_FEE_USD": "N/A",
            "LEASE_DURATION_OPTIONS": extras.get("LEASE_DURATION_OPTIONS", "12 months"),
            "AVAILABLE_DATE": extras.get("AVAILABLE_DATE", "Immediate"),
            "MOVE_IN_SPECIALS": "NONE",
            "UTILITIES_INCLUDED": extras.get("UTILITIES_INCLUDED", "Water | Trash"),
            "UTILITIES_TENANT_PAYS": "Gas | Electric",
            "HOA_FEE_TENANT_RESPONSIBILITY": "N/A",
            "RENTERS_INSURANCE_REQUIRED": "Yes",
            "MIN_CREDIT_SCORE_REQUIRED": "N/A",
            "INCOME_REQUIREMENT": "3x monthly rent",
            "SMOKING_POLICY": "No Smoking",
            "AB_1482_RENT_CAP_STATUS": "Unknown / Verify with Landlord",
            "LOCAL_RENT_CONTROL_ORDINANCE": "N/A",
            "SECURITY_DEPOSIT_CA_LEGAL_CAP_NOTE": "N/A",
            "PROPERTY_TYPE": extras.get("PROPERTY_TYPE", "Single-Family Home"),
            "BEDROOMS": extras.get("BEDROOMS", "3"),
            "BATHROOMS_TOTAL": extras.get("BATHROOMS_TOTAL", "2"),
            "BATHROOMS_BREAKDOWN": "2 Full",
            "LIVING_AREA_SQFT": extras.get("LIVING_AREA_SQFT", "1450"),
            "LOT_SIZE": "N/A",
            "YEAR_BUILT": extras.get("YEAR_BUILT", "1998"),
            "STORIES": "1",
            "FURNISHED_STATUS": "Unfurnished",
            "FLOORING": "Hardwood",
            "HEATING": "Central Forced Air",
            "COOLING_AC": "Central AC",
            "LAUNDRY": "In-Unit Washer/Dryer",
            "APPLIANCES_INCLUDED": extras.get("APPLIANCES_INCLUDED", "Refrigerator | Dishwasher"),
            "FIREPLACE": "No",
            "OUTDOOR_SPACE": "Fenced Yard",
            "POOL_OR_SPA": "None",
            "ACCESSIBILITY_FEATURES": "N/A",
            "SOLAR_PANELS": "N/A",
            "PARKING_TYPE": extras.get("PARKING_TYPE", "Attached Garage"),
            "PARKING_SPACES_COUNT": "2",
            "PARKING_FEE_MONTHLY_USD": "$0 / Included",
            "EV_CHARGING": "NONE",
            "PETS_ALLOWED": extras.get("PETS_ALLOWED", "Yes"),
            "PET_DEPOSIT_USD": extras.get("PET_DEPOSIT_USD", "N/A"),
            "PET_RENT_MONTHLY_USD": "N/A",
            "PET_RESTRICTIONS": "N/A",
            "PRIMARY_IMAGE_URL": extras.get("PRIMARY_IMAGE_URL", "https://example.com/home.png"),
            "ALL_IMAGE_URLS": extras.get("ALL_IMAGE_URLS", "https://example.com/home.png | https://example.com/yard.png"),
            "FLOOR_PLAN_URLS": "NONE",
            "VIRTUAL_TOUR_3D_URLS": extras.get("VIRTUAL_TOUR_3D_URLS", "https://example.com/tour"),
            "VIDEO_TOUR_URLS": "NONE",
            "STREET_VIEW_URL": "https://maps.google.com/?q=" + city.replace(" ", "+"),
            "NEIGHBORHOOD_NAME": extras.get("NEIGHBORHOOD_NAME", "Midtown"),
            "WALK_SCORE": "72 Walker's Paradise",
            "TRANSIT_SCORE": "N/A",
            "BIKE_SCORE": "N/A",
            "ASSIGNED_ELEMENTARY_SCHOOL": "N/A",
            "ASSIGNED_MIDDLE_SCHOOL": "N/A",
            "ASSIGNED_HIGH_SCHOOL": "N/A",
            "NEAREST_TRANSIT_AND_FREEWAYS": "N/A",
            "INTERNET_PROVIDERS_AND_MAX_SPEED": "N/A",
            "NEARBY_ESSENTIALS": "N/A",
            "FEMA_FLOOD_ZONE": "N/A",
            "CAL_FIRE_WILDFIRE_ZONE": "N/A",
            "EARTHQUAKE_AND_LIQUEFACTION_RISK": "N/A",
            "CLIMATE_RISK_SCORES": "N/A",
            "PROPERTY_MANAGER_OR_BROKERAGE": "N/A",
            "LISTING_CONTACT_PHONE": "N/A",
            "LISTING_CONTACT_EMAIL_OR_URL": "N/A",
            "ASSESSOR_OWNER_OF_RECORD": "N/A",
            "ASSESSOR_PARCEL_NUMBER_APN": "N/A",
            "RENTAL_AND_PRICE_HISTORY": "N/A",
            "LISTING_DESCRIPTION_CLEAN": extras.get("LISTING_DESCRIPTION_CLEAN", "Bright rental with a fenced yard."),
            "RED_FLAGS_OR_VERIFY_ITEMS": "NONE",
        }
        lines = [f"---PROPERTY_START [{index}]---"]
        section_breaks = {
            "INPUT_ADDRESS": "[SECTION_01_METADATA]",
            "MONTHLY_RENT_USD": "[SECTION_02_PRICING_AND_LEASE_TERMS]",
            "AB_1482_RENT_CAP_STATUS": "[SECTION_03_CALIFORNIA_TENANT_AND_LEGAL]",
            "PROPERTY_TYPE": "[SECTION_04_PROPERTY_SPECIFICATIONS]",
            "PARKING_TYPE": "[SECTION_05_PARKING_AND_EV]",
            "PETS_ALLOWED": "[SECTION_06_PET_POLICY]",
            "PRIMARY_IMAGE_URL": "[SECTION_07_MEDIA_AND_VIRTUAL_TOURS]",
            "NEIGHBORHOOD_NAME": "[SECTION_08_NEIGHBORHOOD_COMMUTE_AND_CONNECTIVITY]",
            "FEMA_FLOOD_ZONE": "[SECTION_09_CALIFORNIA_HAZARDS_AND_ENVIRONMENT]",
            "PROPERTY_MANAGER_OR_BROKERAGE": "[SECTION_10_OWNERSHIP_AND_MANAGEMENT]",
            "LISTING_DESCRIPTION_CLEAN": "[SECTION_11_SUMMARY_AND_RENTER_NOTES]",
        }
        for key, value in values.items():
            if key in section_breaks:
                lines.append(section_breaks[key])
            lines.append(f"{key}: {value}")
        lines.append(f"---PROPERTY_END [{index}]---")
        return "\n".join(lines)

    def _report(self, properties):
        body = [
            "===BEGIN_CALIFORNIA_RENTAL_REPORT===",
            "REPORT_VERSION: 1.0",
            "STATE: California",
            "GENERATED_DATE_UTC: 2026-12-26",
            f"TOTAL_PROPERTIES: {len(properties)}",
            "",
        ]
        body.extend(properties)
        body.append("===END_CALIFORNIA_RENTAL_REPORT===")
        return "\n".join(body)

    def test_txt_report_single_and_multi_import(self):
        token = self.login()
        single = self._report([
            self._report_property(1, "100 Main St, Sacramento, CA", "Sacramento", "95814"),
        ])
        imported = self.client.post(
            "/api/admin/import",
            headers=self.auth(token),
            json={"text": single, "status": "pending"},
        )
        self.assertEqual(imported.status_code, 201, imported.get_json())
        house = imported.get_json()["created"][0]["house"]
        self.assertEqual(house["city"], "Sacramento")
        self.assertEqual(house["zip_code"], "95814")
        self.assertEqual(house["rent_price"], 3450)
        self.assertEqual(house["beds"], 3)
        self.assertEqual(house["baths"], 2)
        self.assertEqual(house["status"], "pending")
        self.assertIn("COUNTY: Sacramento", house["ai_notes"])
        self.assertTrue(house["pet_friendly"])
        self.assertEqual(house["virtual_tour_url"], "https://example.com/tour")
        self.assertTrue(house["has_virtual_tour"])
        self.assertTrue(house["virtual_tour_enabled"])

        multi = self._report([
            self._report_property(1, "10 First St, Oakland, CA", "Oakland", "94611", rent="$2,800"),
            self._report_property(2, "20 Second St, Berkeley, CA", "Berkeley", "94704", rent="N/A", extras={"ESTIMATED_RENT_USD": "$3,100"}),
        ])
        listed = self.client.post(
            "/api/admin/import",
            headers=self.auth(token),
            json={"text": multi, "status": "delisted"},
        )
        self.assertEqual(listed.status_code, 201, listed.get_json())
        self.assertEqual(listed.get_json()["count"], 2)
        self.assertEqual(listed.get_json()["status"], "delisted")
        houses = self.client.get("/api/admin/houses", headers=self.auth(token)).get_json()["houses"]
        berkeley = next(item for item in houses if item["city"] == "Berkeley")
        self.assertEqual(berkeley["status"], "delisted")
        self.assertEqual(berkeley["rent_price"], 3100)

    def test_txt_report_code_fences_file_upload_and_na_none(self):
        token = self.login()
        report = self._report([
            self._report_property(
                1,
                "55 Pine Ave, Long Beach, CA",
                "Long Beach",
                "90802",
                extras={
                    "PETS_ALLOWED": "N/A",
                    "PRIMARY_IMAGE_URL": "NONE",
                    "ALL_IMAGE_URLS": "NONE",
                    "VIRTUAL_TOUR_3D_URLS": "NONE",
                    "PARKING_TYPE": "N/A",
                    "NEIGHBORHOOD_NAME": "N/A",
                },
            )
        ])
        fenced = "```text\n" + report + "\n```"
        pasted = self.client.post(
            "/api/admin/import",
            headers=self.auth(token),
            json={"text": fenced},
        )
        self.assertEqual(pasted.status_code, 201, pasted.get_json())
        house = pasted.get_json()["created"][0]["house"]
        self.assertEqual(house["city"], "Long Beach")
        self.assertEqual(house["pet_policy"], "")
        self.assertNotIn("N/A", house["parking"])
        self.assertNotIn("Attached Garage", house["parking"])
        self.assertEqual(house["neighborhood"], "")
        self.assertEqual(house["photo_urls"], [])
        self.assertEqual(house["virtual_tour_url"], "")
        self.assertFalse(house["has_virtual_tour"])
        self.assertFalse(house["virtual_tour_enabled"])
        self.assertNotIn("NONE", house["ai_notes"])

        upload = self.client.post(
            "/api/admin/import",
            headers=self.auth(token),
            data={
                "status": "pending",
                "file": (io.BytesIO(report.encode("utf-8")), "california_rental_report.txt"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(upload.status_code, 201, upload.get_json())
        self.assertEqual(upload.get_json()["format"], "report")
        self.assertEqual(upload.get_json()["count"], 1)

    def test_txt_report_malformed_input_errors(self):
        token = self.login()
        empty = self.client.post("/api/admin/import", headers=self.auth(token), json={"text": ""})
        self.assertEqual(empty.status_code, 400)
        self.assertIn("Paste", empty.get_json()["error"])
        not_report = self.client.post(
            "/api/admin/import",
            headers=self.auth(token),
            json={"text": "not a report", "format": "report"},
        )
        self.assertEqual(not_report.status_code, 400)
        self.assertIn("does not look like a Florida or California rental .txt report", not_report.get_json()["error"])
        self.assertNotIn("Could not parse pasted JSON", not_report.get_json()["error"])
        malformed = self.client.post(
            "/api/admin/import",
            headers=self.auth(token),
            json={"text": "===BEGIN_CALIFORNIA_RENTAL_REPORT===\nTOTAL_PROPERTIES: 1\n===END_CALIFORNIA_RENTAL_REPORT==="},
        )
        self.assertEqual(malformed.status_code, 422)
        payload = malformed.get_json()
        self.assertFalse(payload["ok"])
        self.assertIn("property blocks", payload["error"].lower())
        self.assertTrue(payload.get("diagnostics", {}).get("errors"))
        missing_address = self._report([
            self._report_property(1, "100 Main St, Sacramento, CA", "Sacramento", "95814").replace(
                "INPUT_ADDRESS: 100 Main St, Sacramento, CA",
                "INPUT_ADDRESS: N/A",
            ).replace(
                "NORMALIZED_ADDRESS: 100 Main St, Sacramento, CA 95814",
                "NORMALIZED_ADDRESS: N/A",
            )
        ])
        bad_property = self.client.post(
            "/api/admin/import",
            headers=self.auth(token),
            json={"text": missing_address},
        )
        self.assertEqual(bad_property.status_code, 422)
        bad_payload = bad_property.get_json()
        self.assertTrue(bad_payload.get("diagnostics", {}).get("errors"))
        self.assertTrue(any("missing" in str(item).lower() for item in bad_payload["diagnostics"]["errors"]))

    def test_gemini_lookup_parses_txt_report_and_thought_parts(self):
        token = self.login()
        report = self._report([
            self._report_property(1, "100 Main St, Sacramento, CA", "Sacramento", "95814"),
        ])

        def fake_urlopen(req, timeout=10):
            url = req.full_url if hasattr(req, "full_url") else req.get_full_url()
            if "generativelanguage.googleapis.com" in url:
                body = json.loads(req.data.decode("utf-8"))
                self.assertGreaterEqual(body["generationConfig"]["maxOutputTokens"], 8192)
                lookup_prompt = body["contents"][0]["parts"][0]["text"]
                self.assertIn("===BEGIN_CALIFORNIA_RENTAL_REPORT===", lookup_prompt)
                self.assertIn("typically Zillow", lookup_prompt)
                self.assertNotIn("amh.com", lookup_prompt.lower())
                return FakeResponse(
                    {
                        "candidates": [
                            {
                                "finishReason": "STOP",
                                "content": {
                                    "parts": [
                                        {"thought": True, "text": "I should search Zillow first."},
                                        {"text": "```text\n" + report + "\n```"},
                                    ]
                                },
                            }
                        ]
                    }
                )
            if "home.png" in url or "yard.png" in url:
                return FakeResponse(TINY_PNG, content_type="image/png")
            raise OSError("blocked")

        with patch("app.urlopen", side_effect=fake_urlopen):
            res = self.client.post(
                "/api/admin/lookup",
                headers=self.auth(token),
                json={"address": "100 Main St, Sacramento, CA"},
            )
        self.assertEqual(res.status_code, 201, res.get_json())
        house = res.get_json()["house"]
        self.assertEqual(house["city"], "Sacramento")
        self.assertEqual(house["rent_price"], 3450)
        self.assertGreaterEqual(res.get_json()["photos_downloaded"], 1)

    def test_gemini_lookup_error_handling_and_logging(self):
        token = self.login()

        def fake_urlopen(req, timeout=10):
            from urllib.error import HTTPError

            raise HTTPError(
                req.full_url,
                403,
                "forbidden",
                hdrs=None,
                fp=io.BytesIO(b'{"error":{"message":"API key not valid. Please pass a valid API key."}}'),
            )

        with patch("app.urlopen", side_effect=fake_urlopen):
            with self.assertLogs("openporch", level="WARNING") as captured:
                res = self.client.post(
                    "/api/admin/lookup",
                    headers=self.auth(token),
                    json={"address": "100 Main St, Sacramento, CA"},
                )
        self.assertEqual(res.status_code, 502)
        payload = res.get_json()
        self.assertFalse(payload["ok"])
        self.assertIn("GEMINI_API_KEY", payload["error"])
        blob = "\n".join(captured.output)
        self.assertIn("gemini", blob.lower())
        self.assertNotIn("test-gemini-key", blob)

        missing = self.client.post("/api/admin/lookup", headers=self.auth(token), json={"address": ""})
        self.assertEqual(missing.status_code, 400)
        self.assertIn("Address is required", missing.get_json()["error"])

    def _publish_admin_house(self, token, house_id):
        approved = self.client.post(
            f"/api/admin/houses/{house_id}/approve",
            headers=self.auth(token),
            json={"publish": True},
        )
        self.assertEqual(approved.status_code, 200)
        return approved.get_json()["house"]

    def test_virtual_tour_toggle_defaults_and_public_flag(self):
        token = self.login()
        no_tour = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={
                "title": "No tour home",
                "address": "1 Quiet St",
                "city": "Fresno",
                "amenities": ["Tour available"],
                "virtual_tour_url": "",
                "status": "pending",
            },
        )
        self.assertEqual(no_tour.status_code, 201)
        no_tour_house = no_tour.get_json()["house"]
        self.assertFalse(no_tour_house["has_virtual_tour"])
        self.assertFalse(no_tour_house["virtual_tour_enabled"])
        self._publish_admin_house(token, no_tour_house["id"])
        public_none = self.client.get("/api/houses/" + no_tour_house["id"]).get_json()["house"]
        self.assertFalse(public_none["has_virtual_tour"])
        self.assertEqual(public_none["virtual_tour_url"], "")

        imported = self.client.post(
            "/api/admin/import",
            headers=self.auth(token),
            json={
                "text": self._report([
                    self._report_property(
                        1,
                        "55 Pine Ave, Long Beach, CA",
                        "Long Beach",
                        "90802",
                        extras={"VIRTUAL_TOUR_3D_URLS": "N/A", "VIDEO_TOUR_URLS": "https://example.com/video"},
                    )
                ])
            },
        )
        imported_house = imported.get_json()["created"][0]["house"]
        self.assertEqual(imported_house["virtual_tour_url"], "")
        self.assertFalse(imported_house["has_virtual_tour"])

        with_tour = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={
                "title": "Tour home",
                "address": "88 Willow St",
                "city": "San Jose",
                "virtual_tour_url": "https://example.com/tour",
                "status": "pending",
            },
        )
        tour_house = with_tour.get_json()["house"]
        self.assertTrue(tour_house["has_virtual_tour"])
        self.assertTrue(tour_house["virtual_tour_enabled"])
        self._publish_admin_house(token, tour_house["id"])
        public_tour = self.client.get("/api/houses/" + tour_house["id"]).get_json()["house"]
        self.assertTrue(public_tour["has_virtual_tour"])
        self.assertEqual(public_tour["virtual_tour_url"], "https://example.com/tour")
        filtered = self.client.get("/api/houses?has_virtual_tour=1").get_json()
        ids = {item["id"] for item in filtered["houses"]}
        self.assertIn(tour_house["id"], ids)
        self.assertNotIn(no_tour_house["id"], ids)

        disabled = self.client.put(
            f"/api/admin/houses/{tour_house['id']}",
            headers=self.auth(token),
            json={"virtual_tour_url": "https://example.com/tour", "virtual_tour_enabled": False},
        )
        self.assertFalse(disabled.get_json()["house"]["has_virtual_tour"])
        public_disabled = self.client.get("/api/houses/" + tour_house["id"]).get_json()["house"]
        self.assertFalse(public_disabled["has_virtual_tour"])

        cleared = self.client.put(
            f"/api/admin/houses/{tour_house['id']}",
            headers=self.auth(token),
            json={"virtual_tour_url": "NONE", "virtual_tour_enabled": True},
        )
        cleared_house = cleared.get_json()["house"]
        self.assertEqual(cleared_house["virtual_tour_url"], "")
        self.assertFalse(cleared_house["has_virtual_tour"])
        self.assertFalse(cleared_house["virtual_tour_enabled"])

    def test_import_downloads_report_images_or_marks_none_found(self):
        token = self.login()
        report = self._report([
            self._report_property(1, "100 Main St, Sacramento, CA", "Sacramento", "95814"),
        ])

        def fake_ok(req, timeout=10):
            url = req.full_url if hasattr(req, "full_url") else req.get_full_url()
            if "home.png" in url or "yard.png" in url:
                return FakeResponse(TINY_PNG, content_type="image/png")
            raise OSError("blocked")

        with patch("app.urlopen", side_effect=fake_ok):
            imported = self.client.post(
                "/api/admin/import",
                headers=self.auth(token),
                json={"text": report},
            )
        self.assertEqual(imported.status_code, 201, imported.get_json())
        payload = imported.get_json()
        house = payload["created"][0]["house"]
        self.assertGreaterEqual(payload["created"][0]["photos_downloaded"], 1)
        self.assertFalse(payload["created"][0]["no_images_found"])
        self.assertFalse(house["no_images_found"])
        self.assertTrue(house["photos"])
        self.assertTrue((Path(self.app.config["UPLOAD_DIR"]) / house["photos"][0]["filename"]).exists())

        missing = self._report([
            self._report_property(
                1,
                "55 Pine Ave, Long Beach, CA",
                "Long Beach",
                "90802",
                extras={"PRIMARY_IMAGE_URL": "NONE", "ALL_IMAGE_URLS": "N/A"},
            )
        ])
        none_found = self.client.post(
            "/api/admin/import",
            headers=self.auth(token),
            json={"text": missing, "status": "delisted"},
        )
        self.assertEqual(none_found.status_code, 201, none_found.get_json())
        none_payload = none_found.get_json()
        none_house = none_payload["created"][0]["house"]
        self.assertEqual(none_house["status"], "delisted")
        self.assertEqual(none_house["photos"], [])
        self.assertTrue(none_house["no_images_found"])
        self.assertTrue(none_payload["created"][0]["no_images_found"])
        self.assertEqual(none_payload["image_status"], "No images found")
        self.assertEqual(none_payload["houses_without_images"], 1)

        failing = self._report([
            self._report_property(
                1,
                "9 Fail St, Fresno, CA",
                "Fresno",
                "93721",
                extras={
                    "PRIMARY_IMAGE_URL": "https://example.com/missing.png",
                    "ALL_IMAGE_URLS": "https://example.com/missing.png",
                },
            )
        ])

        def fake_fail(req, timeout=10):
            raise OSError("blocked")

        with patch("app.urlopen", side_effect=fake_fail):
            with self.assertLogs("openporch", level="WARNING") as captured:
                failed = self.client.post(
                    "/api/admin/import",
                    headers=self.auth(token),
                    json={"text": failing},
                )
        self.assertEqual(failed.status_code, 201, failed.get_json())
        failed_payload = failed.get_json()
        failed_house = failed_payload["created"][0]["house"]
        self.assertEqual(failed_house["city"], "Fresno")
        self.assertEqual(failed_house["photos"], [])
        self.assertTrue(failed_house["no_images_found"])
        self.assertTrue(failed_payload["created"][0]["no_images_found"])
        self.assertEqual(failed_payload["image_status"], "No images found")
        self.assertTrue(failed_payload["created"][0]["photos_skipped"])
        blob = "\n".join(captured.output)
        self.assertIn("image download failed", blob)
        self.assertNotIn("test-gemini-key", blob)

    def _solve_robot(self):
        challenge = self.client.get("/api/auth/robot-challenge").get_json()
        question = challenge["question"]
        if question.startswith("What is ") and question.endswith("?"):
            expr = question[len("What is ") : -1]
            if " + " in expr:
                left, right = expr.split(" + ")
                answer = str(int(left) + int(right))
            else:
                left, right = expr.split(" - ")
                answer = str(int(left) - int(right))
        else:
            answer = question.replace("Type the word ", "")
        return challenge["challenge_id"], answer

    def _register_robot_renter(self, email="renter@example.com", name="Casey Renter"):
        challenge_id, answer = self._solve_robot()
        res = self.client.post(
            "/api/renter/register",
            json={
                "full_name": name,
                "email": email,
                "password": "renter-pass",
                "phone": "831-555-0199",
                "move_in_date": "2026-04-01",
                "robot_challenge_id": challenge_id,
                "robot_answer": answer,
            },
        )
        self.assertEqual(res.status_code, 201, res.get_json())
        return res.get_json()

    def _publish_house(self, **fields):
        token = self.login()
        payload = {
            "title": fields.get("title") or "Carmel cottage",
            "address": fields.get("address") or "12 Ocean Ave",
            "city": fields.get("city") or "Carmel-by-the-Sea",
            "zip_code": fields.get("zip_code") or "93921",
            "rent_price": fields.get("rent_price") or 5400,
            "beds": fields.get("beds") or 3,
            "baths": fields.get("baths") or 2,
            "status": "delisted",
        }
        created = self.client.post("/api/admin/houses", headers=self.auth(token), json=payload)
        house_id = created.get_json()["house"]["id"]
        self.client.post(
            f"/api/admin/houses/{house_id}/status",
            headers=self.auth(token),
            json={"status": "public"},
        )
        return house_id

    def _default_application_answers(self, **overrides):
        payload = {
            "first_name": "Ada",
            "last_name": "Lovelace",
            "email": "ada@example.com",
            "phone": "949-555-0100",
            "current_street": "12 Ocean Ave",
            "current_city": "Carmel-by-the-Sea",
            "current_state": "CA",
            "current_zip": "93921",
            "lease_term": "12 Months",
            "move_in_date": "2026-03-01",
            "terms_accepted": "yes",
        }
        payload.update(overrides)
        return payload

    def test_robot_registration_login_and_challenge_rules(self):
        challenge_id, answer = self._solve_robot()
        wrong = self.client.post(
            "/api/renter/register",
            json={
                "full_name": "Wrong Answer",
                "email": "wrong@example.com",
                "password": "renter-pass",
                "phone": "831-555-0101",
                "move_in_date": "2026-05-01",
                "robot_challenge_id": challenge_id,
                "robot_answer": "NOPE",
            },
        )
        self.assertEqual(wrong.status_code, 400)
        reused = self.client.post(
            "/api/renter/register",
            json={
                "full_name": "Reuse",
                "email": "reuse@example.com",
                "password": "renter-pass",
                "phone": "831-555-0102",
                "move_in_date": "2026-05-01",
                "robot_challenge_id": challenge_id,
                "robot_answer": answer,
            },
        )
        self.assertEqual(reused.status_code, 400)

        registered = self._register_robot_renter()
        self.assertTrue(registered["token"])
        self.assertEqual(registered["user"]["full_name"], "Casey Renter")
        me = self.client.get("/api/renter/me", headers=self.auth(registered["token"]))
        self.assertEqual(me.status_code, 200)
        login = self.client.post("/api/renter/login", json={"email": "renter@example.com", "password": "renter-pass"})
        self.assertEqual(login.status_code, 200)
        token = self.login()
        renters = self.client.get("/api/admin/renters", headers=self.auth(token)).get_json()["renters"]
        self.assertEqual(renters[0]["email"], "renter@example.com")
        self.assertTrue(renters[0]["email_verified"])

    def test_email_verification_resend_and_lockout(self):
        token = self.login()
        switched = self.client.put(
            "/api/admin/settings",
            headers=self.auth(token),
            json={"signup_verification_mode": "email"},
        )
        self.assertEqual(switched.status_code, 200)
        self.assertEqual(self.client.get("/api/settings").get_json()["settings"]["signup_verification_mode"], "email")
        bad_mode = self.client.put(
            "/api/admin/settings",
            headers=self.auth(token),
            json={"signup_verification_mode": "sms"},
        )
        self.assertEqual(bad_mode.status_code, 400)

        captured = {}

        def fake_send(to_email, subject, body):
            captured["email"] = to_email
            captured["body"] = body
            return True, None

        with patch("app.send_email", side_effect=fake_send):
            registered = self.client.post(
                "/api/renter/register",
                json={
                    "full_name": "Email Renter",
                    "email": "emailrenter@example.com",
                    "password": "renter-pass",
                    "phone": "831-555-0144",
                    "move_in_date": "2026-06-15",
                },
            )
            self.assertEqual(registered.status_code, 201)
            self.assertTrue(registered.get_json()["email_verification_required"])
            code = re.search(r"\b(\d{6})\b", captured["body"]).group(1)
            blocked = self.client.post(
                "/api/renter/login",
                json={"email": "emailrenter@example.com", "password": "renter-pass"},
            )
            self.assertEqual(blocked.status_code, 403)
            self.assertTrue(blocked.get_json()["needs_verification"])
            cooldown = self.client.post("/api/renter/resend-verification", json={"email": "emailrenter@example.com"})
            self.assertEqual(cooldown.status_code, 429)
            for _ in range(7):
                bad = self.client.post(
                    "/api/renter/verify-email",
                    json={"email": "emailrenter@example.com", "code": "000000"},
                )
                self.assertEqual(bad.status_code, 400)
            locked = self.client.post(
                "/api/renter/verify-email",
                json={"email": "emailrenter@example.com", "code": "000000"},
            )
            self.assertEqual(locked.status_code, 429)

        with patch("app.send_email", side_effect=fake_send):
            # Unlock by clearing lock in a fresh registration path: create another renter and verify successfully.
            registered = self.client.post(
                "/api/renter/register",
                json={
                    "full_name": "Verified Renter",
                    "email": "verified@example.com",
                    "password": "renter-pass",
                    "phone": "831-555-0155",
                    "move_in_date": "2026-07-01",
                },
            )
            self.assertEqual(registered.status_code, 201)
            code = re.search(r"\b(\d{6})\b", captured["body"]).group(1)
            verified = self.client.post(
                "/api/renter/verify-email",
                json={"email": "verified@example.com", "code": code},
            )
            self.assertEqual(verified.status_code, 200)
            self.assertTrue(verified.get_json()["token"])

        switched_back = self.client.put(
            "/api/admin/settings",
            headers=self.auth(token),
            json={"signup_verification_mode": "robot"},
        )
        self.assertEqual(switched_back.status_code, 200)

    def test_discord_notifications_include_renter_name(self):
        token = self.login()
        self.client.put(
            "/api/admin/settings",
            headers=self.auth(token),
            json={"discord_webhook_url": "https://discord.example/webhook"},
        )
        house_id = self._publish_house()
        registered = self._register_robot_renter(email="discord@example.com", name="Jordan Hale")
        renter_headers = {
            **self.auth(registered["token"]),
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/122.0.0.0",
        }
        posts = []

        def fake_discord(webhook_url, payload):
            posts.append({"url": webhook_url, "payload": payload})
            return 204, b""

        with patch("app._discord_post", side_effect=fake_discord):
            visit = self.client.post(
                "/api/track/visit",
                headers=renter_headers,
                json={"path": "/", "referrer": "https://google.com", "user_agent": renter_headers["User-Agent"]},
            )
            self.assertEqual(visit.status_code, 200)
            viewed = self.client.post("/api/track/house-view", headers=renter_headers, json={"house_id": house_id})
            self.assertEqual(viewed.status_code, 200)
            phone = self.client.post("/api/track/phone-view", headers=renter_headers, json={"house_id": house_id})
            self.assertEqual(phone.status_code, 200)
            self.assertEqual(phone.get_json()["phone"], "(442) 439-3098")
            applied = self.client.post(
                "/api/applications",
                headers=renter_headers,
                json=self._default_application_answers(
                    first_name="Jordan",
                    last_name="Hale",
                    email="discord@example.com",
                    phone="831-555-0199",
                    house_id=house_id,
                    move_in_date="2026-04-01",
                ),
            )
            self.assertEqual(applied.status_code, 201)

        self.assertGreaterEqual(len(posts), 4)
        blob = json.dumps(posts)
        self.assertIn("Jordan Hale", blob)
        self.assertIn("12 Ocean Ave", blob)
        titles = [item["payload"]["embeds"][0]["title"] for item in posts]
        self.assertTrue(any("visited" in title.lower() for title in titles))
        self.assertTrue(any("House address viewed" in title for title in titles))
        self.assertTrue(any("Phone number viewed" in title for title in titles))
        self.assertTrue(any("application" in title.lower() for title in titles))

    def test_admin_password_change_and_login(self):
        token = self.login()
        short = self.client.post(
            "/api/admin/change-password",
            headers=self.auth(token),
            json={"current_password": "test-admin-password", "new_password": "short"},
        )
        self.assertEqual(short.status_code, 400)
        changed = self.client.post(
            "/api/admin/change-password",
            headers=self.auth(token),
            json={"current_password": "test-admin-password", "new_password": "new-admin-pass"},
        )
        self.assertEqual(changed.status_code, 200)
        self.assertTrue(changed.get_json()["token"])
        old = self.client.post("/api/admin/login", json={"password": "test-admin-password"})
        self.assertEqual(old.status_code, 401)
        fresh = self.client.post("/api/admin/login", json={"password": "new-admin-pass"})
        self.assertEqual(fresh.status_code, 200)
        stats = self.client.get("/api/admin/stats", headers=self.auth(fresh.get_json()["token"]))
        self.assertEqual(stats.status_code, 200)

    def test_user_signup_login_and_saved_houses(self):
        house_id = self._publish_house(title="Save Me House", address="15 Save St", city="Oakland")
        denied = self.client.post("/api/users/saved-houses", json={"house_id": house_id})
        self.assertEqual(denied.status_code, 401)
        short = self.client.post("/api/users/signup", json={"email": "saver@example.com", "password": "short"})
        self.assertEqual(short.status_code, 400)
        created = self.client.post("/api/users/signup", json={"email": "saver@example.com", "password": "save-pass-1"})
        self.assertEqual(created.status_code, 201, created.get_json())
        token = created.get_json()["token"]
        me = self.client.get("/api/users/me", headers=self.auth(token))
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.get_json()["user"]["email"], "saver@example.com")
        saved = self.client.post("/api/users/saved-houses", headers=self.auth(token), json={"house_id": house_id})
        self.assertEqual(saved.status_code, 201, saved.get_json())
        listed = self.client.get("/api/users/saved-houses", headers=self.auth(token)).get_json()
        self.assertEqual(listed["ids"], [house_id])
        removed = self.client.delete("/api/users/saved-houses/" + house_id, headers=self.auth(token))
        self.assertEqual(removed.status_code, 200)
        self.assertEqual(removed.get_json()["ids"], [])
        login = self.client.post("/api/users/login", json={"email": "saver@example.com", "password": "save-pass-1"})
        self.assertEqual(login.status_code, 200)
        logout = self.client.post("/api/users/logout", headers=self.auth(login.get_json()["token"]))
        self.assertEqual(logout.status_code, 200)
        after = self.client.get("/api/users/me", headers=self.auth(login.get_json()["token"]))
        self.assertEqual(after.status_code, 401)

    def test_share_page_includes_open_graph_and_first_image(self):
        token = self.login()
        created = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={
                "title": "Share Villa",
                "address": "88 Willow St",
                "city": "San Jose",
                "zip_code": "95125",
                "rent_price": 4200,
                "beds": 3,
                "baths": 2,
                "sqft": 1450,
                "status": "delisted",
            },
        )
        house_id = created.get_json()["house"]["id"]
        upload = self.client.post(
            f"/api/admin/houses/{house_id}/photos",
            headers=self.auth(token),
            data={
                "photos": [
                    (io.BytesIO(TINY_PNG), "cover.png"),
                    (io.BytesIO(TINY_PNG), "second.png"),
                ]
            },
            content_type="multipart/form-data",
        )
        photos = upload.get_json()["house"]["photos"]
        self.client.put(
            f"/api/admin/houses/{house_id}/photos",
            headers=self.auth(token),
            json={"order": [photos[1]["id"], photos[0]["id"]]},
        )
        self.client.post(
            f"/api/admin/houses/{house_id}/status",
            headers=self.auth(token),
            json={"status": "public"},
        )
        public = self.client.get("/api/houses/" + house_id).get_json()["house"]
        first = public["photos"][0]
        self.assertTrue(first["cover"])
        self.assertEqual(public["cover_url"], first["url"])
        page = self.client.get("/share/" + house_id + "?site=https://example.com/openporch/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("text/html", page.content_type)
        html = page.get_data(as_text=True)
        self.assertIn('property="og:type" content="website"', html)
        self.assertIn('property="og:title" content="Share Villa"', html)
        self.assertIn("$4,200/mo", html)
        self.assertIn("3 bd", html)
        self.assertIn("2 ba", html)
        self.assertIn("1450 sqft", html)
        self.assertIn("San Jose", html)
        self.assertIn('property="og:image" content="http://localhost' + first["url"] + '"', html)
        self.assertIn('rel="icon" href="/logo.svg"', html)
        self.assertIn('rel="apple-touch-icon" href="/apple-touch-icon.png"', html)
        icon = self.client.get("/logo.svg")
        self.assertEqual(icon.status_code, 200)
        self.assertIn("image/svg+xml", icon.content_type)
        apple = self.client.get("/apple-touch-icon.png")
        self.assertEqual(apple.status_code, 200)
        self.assertIn("image/png", apple.content_type)
        self.assertIn('name="twitter:card" content="summary_large_image"', html)
        self.assertIn('name="twitter:image"', html)
        self.assertIn("window.location.replace", html)
        self.assertIn("https://example.com/openporch/?house=" + house_id, html)
        local = self.client.get("/share/" + house_id + "?site=http://127.0.0.1:8000/index.html")
        local_html = local.get_data(as_text=True)
        self.assertIn("http://127.0.0.1:8000/?house=" + house_id, local_html)
        self.assertNotIn("index.html", local_html)
        self.assertNotIn(".html", local_html)
        self.assertNotIn("http-equiv=\"refresh\"", html)
        missing = self.client.get("/share/does-not-exist")
        self.assertEqual(missing.status_code, 404)

    def test_other_site_rent_prices_parse_store_and_public_api(self):
        token = self.login()
        report = self._report([
            self._report_property(
                1,
                "100 Main St, Sacramento, CA",
                "Sacramento",
                "95814",
                rent="$3,200",
                extras={
                    "OTHER_SITE_RENT_PRICES": (
                        "Zillow: $3,450/mo | Redfin: $3,500/mo :: https://www.redfin.com/example | "
                        "Apartments.com :: $3,400/mo :: https://www.apartments.com/example"
                    )
                },
            )
        ])
        imported = self.client.post(
            "/api/admin/import",
            headers=self.auth(token),
            json={"text": report, "status": "delisted"},
        )
        self.assertEqual(imported.status_code, 201, imported.get_json())
        house = imported.get_json()["created"][0]["house"]
        comparisons = house["rent_comparisons"]
        self.assertEqual([item["source"] for item in comparisons], ["Zillow", "Redfin", "Apartments.com"])
        self.assertEqual([item["price"] for item in comparisons], [3450, 3500, 3400])
        self.assertEqual(comparisons[1]["url"], "https://www.redfin.com/example")
        self.assertEqual(comparisons[2]["url"], "https://www.apartments.com/example")
        house_id = house["id"]

        updated = self.client.put(
            f"/api/admin/houses/{house_id}",
            headers=self.auth(token),
            json={
                "rent_comparisons": [
                    {"source": "Zillow", "price": 3495, "url": "https://www.zillow.com/example"},
                    {"source": "HotPads", "price": "$3,425/mo"},
                ]
            },
        )
        self.assertEqual(updated.status_code, 200, updated.get_json())
        saved = updated.get_json()["house"]["rent_comparisons"]
        self.assertEqual(saved[0]["source"], "Zillow")
        self.assertEqual(saved[0]["price"], 3495)
        self.assertEqual(saved[0]["url"], "https://www.zillow.com/example")
        self.assertEqual(saved[1]["source"], "HotPads")
        self.assertEqual(saved[1]["price"], 3425)

        published = self.client.post(
            f"/api/admin/houses/{house_id}/status",
            headers=self.auth(token),
            json={"status": "public"},
        )
        self.assertEqual(published.status_code, 200, published.get_json())
        public_list = self.client.get("/api/houses?full=1").get_json()["houses"]
        public_house = next(item for item in public_list if item["id"] == house_id)
        self.assertEqual(public_house["rent_comparisons"][0]["source"], "Zillow")
        self.assertEqual(public_house["rent_price"], 3200)
        detail = self.client.get(f"/api/houses/{house_id}").get_json()["house"]
        self.assertEqual(len(detail["rent_comparisons"]), 2)
        self.assertNotIn("ai_notes", detail)

        json_import = self.client.post(
            "/api/admin/import",
            headers=self.auth(token),
            json={
                "title": "JSON compare house",
                "address": "12 Pine St",
                "city": "Oakland",
                "rent_price": 2800,
                "OTHER_SITE_RENT_PRICES": "Zumper: $2,950/mo | Craigslist: N/A",
            },
        )
        self.assertEqual(json_import.status_code, 201, json_import.get_json())
        json_house = json_import.get_json()["created"][0]["house"]
        self.assertEqual(json_house["rent_comparisons"], [{"source": "Zumper", "price": 2950}])

    def test_other_site_rent_prices_none_na_and_legacy_reports(self):
        token = self.login()
        none_report = self._report([
            self._report_property(
                1,
                "200 Oak St, Sacramento, CA",
                "Sacramento",
                "95814",
                extras={"OTHER_SITE_RENT_PRICES": "NONE"},
            )
        ])
        none_import = self.client.post(
            "/api/admin/import",
            headers=self.auth(token),
            json={"text": none_report},
        )
        self.assertEqual(none_import.status_code, 201, none_import.get_json())
        self.assertEqual(none_import.get_json()["created"][0]["house"]["rent_comparisons"], [])

        na_report = self._report([
            self._report_property(
                1,
                "300 Pine St, Sacramento, CA",
                "Sacramento",
                "95814",
                extras={"OTHER_SITE_RENT_PRICES": "N/A"},
            )
        ])
        na_import = self.client.post(
            "/api/admin/import",
            headers=self.auth(token),
            json={"text": na_report},
        )
        self.assertEqual(na_import.status_code, 201, na_import.get_json())
        self.assertEqual(na_import.get_json()["created"][0]["house"]["rent_comparisons"], [])

        legacy = self._report([
            self._report_property(1, "400 Cedar St, Sacramento, CA", "Sacramento", "95814")
        ]).replace("OTHER_SITE_RENT_PRICES: NONE\n", "")
        self.assertNotIn("OTHER_SITE_RENT_PRICES", legacy)
        legacy_import = self.client.post(
            "/api/admin/import",
            headers=self.auth(token),
            json={"text": legacy},
        )
        self.assertEqual(legacy_import.status_code, 201, legacy_import.get_json())
        self.assertEqual(legacy_import.get_json()["created"][0]["house"]["rent_comparisons"], [])

        competitor = self._report([
            self._report_property(1, "500 Maple St, Sacramento, CA", "Sacramento", "95814")
        ]).replace(
            "OTHER_SITE_RENT_PRICES: NONE",
            "COMPETITOR_RENT_PRICES: Realtor.com: $3,600/mo",
        )
        competitor_import = self.client.post(
            "/api/admin/import",
            headers=self.auth(token),
            json={"text": competitor},
        )
        self.assertEqual(competitor_import.status_code, 201, competitor_import.get_json())
        self.assertEqual(
            competitor_import.get_json()["created"][0]["house"]["rent_comparisons"],
            [{"source": "Realtor.com", "price": 3600}],
        )

    def test_official_rent_keeps_reported_price(self):
        token = self.login()
        higher_monthly = self._report([
            self._report_property(
                1,
                "610 Low Rent Ave, Sacramento, CA",
                "Sacramento",
                "95814",
                rent="$3,600",
                extras={
                    "OTHER_SITE_RENT_PRICES": "Zillow: $3,450/mo | Apartments.com: $3,400/mo | Redfin: $3,500/mo"
                },
            )
        ])
        imported = self.client.post(
            "/api/admin/import",
            headers=self.auth(token),
            json={"text": higher_monthly, "status": "delisted"},
        )
        self.assertEqual(imported.status_code, 201, imported.get_json())
        house = imported.get_json()["created"][0]["house"]
        self.assertEqual(house["rent_price"], 3600)
        self.assertEqual(house["deposit"], 3600)
        self.assertEqual([item["price"] for item in house["rent_comparisons"]], [3450, 3400, 3500])
        house_id = house["id"]

        override = self.client.put(
            f"/api/admin/houses/{house_id}",
            headers=self.auth(token),
            json={"rent_price": 3550, "deposit": 1800},
        )
        self.assertEqual(override.status_code, 200, override.get_json())
        self.assertEqual(override.get_json()["house"]["rent_price"], 3550)
        self.assertEqual(override.get_json()["house"]["deposit"], 3550)
        self.assertEqual(len(override.get_json()["house"]["rent_comparisons"]), 3)

        missing_monthly = self._report([
            self._report_property(
                1,
                "620 Source Only St, Sacramento, CA",
                "Sacramento",
                "95814",
                rent="N/A",
                extras={
                    "ESTIMATED_RENT_USD": "$3,900",
                    "OTHER_SITE_RENT_PRICES": "Redfin: $3,200/mo | Zillow: $3,350/mo",
                },
            )
        ])
        missing_import = self.client.post(
            "/api/admin/import",
            headers=self.auth(token),
            json={"text": missing_monthly},
        )
        self.assertEqual(missing_import.status_code, 201, missing_import.get_json())
        missing_house = missing_import.get_json()["created"][0]["house"]
        self.assertEqual(missing_house["rent_price"], 3900)
        self.assertEqual([item["source"] for item in missing_house["rent_comparisons"]], ["Redfin", "Zillow"])

        json_import = self.client.post(
            "/api/admin/import",
            headers=self.auth(token),
            json={
                "title": "JSON official rent",
                "address": "630 Market St",
                "city": "Oakland",
                "rent_price": 3600,
                "rent_comparisons": [
                    {"source": "Zillow", "price": 3495},
                    {"source": "HotPads", "price": 3375},
                ],
            },
        )
        self.assertEqual(json_import.status_code, 201, json_import.get_json())
        json_house = json_import.get_json()["created"][0]["house"]
        self.assertEqual(json_house["rent_price"], 3600)
        self.assertEqual(json_house["deposit"], 3600)
        self.assertEqual(len(json_house["rent_comparisons"]), 2)

        report = self._report([
            self._report_property(
                1,
                "640 Lookup Ln, Sacramento, CA",
                "Sacramento",
                "95814",
                rent="$3,800",
                extras={"OTHER_SITE_RENT_PRICES": "Zumper: $3,250/mo | Craigslist: $3,300/mo"},
            )
        ])

        def fake_urlopen(req, timeout=10):
            url = req.full_url if hasattr(req, "full_url") else req.get_full_url()
            if "generativelanguage.googleapis.com" in url:
                return FakeResponse(
                    {
                        "candidates": [
                            {
                                "finishReason": "STOP",
                                "content": {"parts": [{"text": report}]},
                            }
                        ]
                    }
                )
            if "home.png" in url or "yard.png" in url:
                return FakeResponse(TINY_PNG, content_type="image/png")
            raise OSError("blocked")

        with patch("app.urlopen", side_effect=fake_urlopen):
            lookup = self.client.post(
                "/api/admin/lookup",
                headers=self.auth(token),
                json={"address": "640 Lookup Ln, Sacramento, CA"},
            )
        self.assertEqual(lookup.status_code, 201, lookup.get_json())
        lookup_house = lookup.get_json()["house"]
        self.assertEqual(lookup_house["rent_price"], 3800)
        self.assertEqual(lookup_house["deposit"], 3800)
        self.assertEqual([item["price"] for item in lookup_house["rent_comparisons"]], [3250, 3300])

    def _custom_application_schema(self):
        return {
            "title": "Custom rental application",
            "intro": "Please complete every required question.",
            "fields": [
                {"id": "full_name", "type": "short_text", "label": "Full name", "required": True},
                {"id": "email", "type": "short_text", "label": "Email", "required": True},
                {"id": "about", "type": "long_text", "label": "About you", "required": True},
                {"id": "occupants", "type": "number", "label": "Occupants", "required": True, "min": 1},
                {"id": "move_in_date", "type": "date", "label": "Move-in date", "required": True},
                {"id": "has_pets", "type": "yes_no", "label": "Do you have pets?", "required": True},
                {"id": "lease_term", "type": "dropdown", "label": "Lease term", "required": True, "options": ["12 months", "Flexible"]},
                {"id": "contact_pref", "type": "single_select", "label": "Preferred contact", "required": True, "options": ["Email", "Phone"]},
                {"id": "amenities", "type": "multi_select", "label": "Must-have amenities", "required": True, "options": ["Parking", "Yard", "Laundry"]},
                {
                    "id": "income_docs",
                    "type": "file_upload",
                    "label": "Income documents",
                    "required": True,
                    "multiple": True,
                    "accept": ["image", "pdf", "document"],
                },
                {"id": "phone", "type": "short_text", "label": "Phone", "required": False},
            ],
        }

    def test_application_form_schema_default_save_and_validation(self):
        public = self.client.get("/api/application-form")
        self.assertEqual(public.status_code, 200)
        schema = public.get_json()["schema"]
        self.assertEqual(schema["title"], "Rental application")
        ids = [field["id"] for field in schema["fields"]]
        self.assertIn("first_name", ids)
        self.assertIn("last_name", ids)
        self.assertIn("email", ids)
        self.assertIn("terms_accepted", ids)
        self.assertNotIn("ssn", ids)
        self.assertNotIn("full_name", ids)
        denied = self.client.put("/api/admin/application-form", json={"schema": schema})
        self.assertEqual(denied.status_code, 401)
        token = self.login()
        admin = self.client.get("/api/admin/application-form", headers=self.auth(token))
        self.assertEqual(admin.status_code, 200)
        self.assertTrue(admin.get_json()["default_schema"]["fields"])
        custom = self._custom_application_schema()
        custom["fields"] = list(reversed(custom["fields"]))
        saved = self.client.put(
            "/api/admin/application-form",
            headers=self.auth(token),
            json={"schema": custom},
        )
        self.assertEqual(saved.status_code, 200, saved.get_json())
        saved_ids = [field["id"] for field in saved.get_json()["schema"]["fields"]]
        self.assertEqual(saved_ids[0], "phone")
        self.assertEqual(saved_ids[-1], "full_name")
        public_saved = self.client.get("/api/application-form").get_json()["schema"]
        types = {field["type"] for field in public_saved["fields"]}
        self.assertEqual(
            types,
            {
                "short_text",
                "long_text",
                "number",
                "date",
                "yes_no",
                "dropdown",
                "single_select",
                "multi_select",
                "file_upload",
            },
        )
        posted = self.client.post(
            "/api/admin/application-form",
            headers=self.auth(token),
            json={"schema": custom},
        )
        self.assertEqual(posted.status_code, 200)
        bad_type = self.client.put(
            "/api/admin/application-form",
            headers=self.auth(token),
            json={"schema": {"title": "Bad", "fields": [{"id": "x", "type": "slider", "label": "Nope"}]}},
        )
        self.assertEqual(bad_type.status_code, 400)
        empty = self.client.put(
            "/api/admin/application-form",
            headers=self.auth(token),
            json={"schema": {"title": "Empty", "fields": []}},
        )
        self.assertEqual(empty.status_code, 400)
        missing_options = self.client.put(
            "/api/admin/application-form",
            headers=self.auth(token),
            json={"schema": {"title": "Opts", "fields": [{"id": "choice", "type": "dropdown", "label": "Choice"}]}},
        )
        self.assertEqual(missing_options.status_code, 400)
        duplicate = self.client.put(
            "/api/admin/application-form",
            headers=self.auth(token),
            json={
                "schema": {
                    "title": "Dup",
                    "fields": [
                        {"id": "full_name", "type": "short_text", "label": "Name"},
                        {"id": "full_name", "type": "short_text", "label": "Name again"},
                    ],
                }
            },
        )
        self.assertEqual(duplicate.status_code, 400)

    def test_dynamic_application_submit_pdf_and_zip(self):
        import zipfile

        token = self.login()
        house_id = self._publish_house(title="Form House", address="9 Form St", city="Oakland")
        schema = self._custom_application_schema()
        saved = self.client.put(
            "/api/admin/application-form",
            headers=self.auth(token),
            json={"schema": schema},
        )
        self.assertEqual(saved.status_code, 200, saved.get_json())
        missing_file = self.client.post(
            "/api/applications",
            data={
                "answers": json.dumps(
                    {
                        "full_name": "Mina Patel",
                        "email": "mina@example.com",
                        "about": "Quiet renter",
                        "occupants": "2",
                        "move_in_date": "2026-05-01",
                        "has_pets": "no",
                        "lease_term": "12 months",
                        "contact_pref": "Email",
                        "amenities": ["Parking", "Yard"],
                        "phone": "510-555-0144",
                    }
                )
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(missing_file.status_code, 400)
        submitted = self.client.post(
            "/api/applications",
            data={
                "answers": json.dumps(
                    {
                        "full_name": "Mina Patel",
                        "email": "mina@example.com",
                        "about": "Quiet renter looking for a yard.",
                        "occupants": "2",
                        "move_in_date": "2026-05-01",
                        "has_pets": "yes",
                        "lease_term": "12 months",
                        "contact_pref": "Email",
                        "amenities": ["Parking", "Yard"],
                        "phone": "510-555-0144",
                        "house_id": house_id,
                    }
                ),
                "house_id": house_id,
                "file__income_docs": [
                    (io.BytesIO(TINY_PNG), "paystub.png"),
                    (io.BytesIO(b"%PDF-1.4 test document"), "offer.pdf"),
                ],
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(submitted.status_code, 201, submitted.get_json())
        app_id = submitted.get_json()["id"]
        listed = self.client.get("/api/admin/applications", headers=self.auth(token)).get_json()["applications"]
        self.assertEqual(len(listed), 1)
        application = listed[0]
        self.assertEqual(application["full_name"], "Mina Patel")
        self.assertEqual(application["email"], "mina@example.com")
        self.assertEqual(application["file_count"], 2)
        self.assertEqual(application["answers"]["has_pets"], "yes")
        self.assertEqual(application["answers"]["amenities"], ["Parking", "Yard"])
        self.assertEqual(application["form_snapshot"]["title"], "Custom rental application")
        detail = self.client.get(f"/api/admin/applications/{app_id}", headers=self.auth(token)).get_json()["application"]
        self.assertEqual(len(detail["attachments"]), 2)
        upload_root = Path(self.app.config["UPLOAD_DIR"]) / "applications" / app_id
        self.assertTrue(upload_root.exists())
        stored = list(upload_root.iterdir())
        self.assertEqual(len(stored), 2)
        file_res = self.client.get(detail["attachments"][0]["url"], headers=self.auth(token))
        self.assertEqual(file_res.status_code, 200)
        denied_file = self.client.get(detail["attachments"][0]["url"])
        self.assertEqual(denied_file.status_code, 401)

        edited = self._custom_application_schema()
        edited["fields"][0]["label"] = "Applicant legal name"
        self.client.put("/api/admin/application-form", headers=self.auth(token), json={"schema": edited})
        frozen = self.client.get(f"/api/admin/applications/{app_id}", headers=self.auth(token)).get_json()["application"]
        self.assertEqual(frozen["form_snapshot"]["fields"][0]["label"], "Full name")

        pdf = self.client.get(f"/api/admin/applications/{app_id}/pdf", headers=self.auth(token))
        self.assertEqual(pdf.status_code, 200)
        self.assertTrue(pdf.data.startswith(b"%PDF-"))
        denied_pdf = self.client.get(f"/api/admin/applications/{app_id}/pdf")
        self.assertEqual(denied_pdf.status_code, 401)

        second = self.client.post(
            "/api/applications",
            data={
                "answers": json.dumps(
                    {
                        "full_name": "Owen Brooks",
                        "email": "owen@example.com",
                        "about": "Relocating for work.",
                        "occupants": "1",
                        "move_in_date": "2026-06-15",
                        "has_pets": "no",
                        "lease_term": "Flexible",
                        "contact_pref": "Phone",
                        "amenities": ["Laundry"],
                        "phone": "510-555-0199",
                    }
                ),
                "file__income_docs": (io.BytesIO(TINY_PNG), "id-card.png"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(second.status_code, 201, second.get_json())
        second_id = second.get_json()["id"]

        selected = self.client.post(
            "/api/admin/applications/export-zip",
            headers=self.auth(token),
            json={"ids": [app_id]},
        )
        self.assertEqual(selected.status_code, 200)
        self.assertEqual(selected.mimetype, "application/zip")
        with zipfile.ZipFile(io.BytesIO(selected.data)) as archive:
            names = archive.namelist()
            pdf_name = next(name for name in names if name.endswith("/application.pdf"))
            self.assertTrue(archive.read(pdf_name).startswith(b"%PDF-"))
            self.assertTrue(any("/attachments/" in name and name.endswith("paystub.png") for name in names))
            self.assertTrue(any("/attachments/" in name and name.endswith("offer.pdf") for name in names))
            self.assertFalse(any(second_id in name for name in names))

        all_zip = self.client.post(
            "/api/admin/applications/export-zip",
            headers=self.auth(token),
            json={"all": True},
        )
        self.assertEqual(all_zip.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(all_zip.data)) as archive:
            names = archive.namelist()
            folders = {name.split("/")[0] for name in names}
            self.assertEqual(len(folders), 2)
            self.assertTrue(any(app_id in folder for folder in folders))
            self.assertTrue(any(second_id in folder for folder in folders))
            self.assertEqual(sum(1 for name in names if name.endswith("/application.pdf")), 2)
            self.assertTrue(any(name.endswith("id-card.png") for name in names))
        denied_zip = self.client.post("/api/admin/applications/export-zip", json={"all": True})
        self.assertEqual(denied_zip.status_code, 401)

    def test_hightower_default_schema_identity_pdf_and_migration(self):
        public = self.client.get("/api/application-form")
        self.assertEqual(public.status_code, 200)
        schema = public.get_json()["schema"]
        ids = [field["id"] for field in schema["fields"]]
        for field_id in (
            "first_name",
            "last_name",
            "email",
            "phone",
            "dob",
            "current_street",
            "current_city",
            "current_state",
            "current_zip",
            "lease_term",
            "move_in_date",
            "employer",
            "monthly_income",
            "employed_since",
            "prev_landlord",
            "prev_address",
            "leaving_reason",
            "other_occupants",
            "pets",
            "emergency_first",
            "emergency_last",
            "emergency_phone",
            "reference_name",
            "reference_phone",
            "eviction",
            "bankruptcy",
            "felony",
            "collections",
            "background_explain",
            "terms_accepted",
        ):
            self.assertIn(field_id, ids)
        blocked = ("ssn", "social_security", "card_number", "cvv", "routing_number", "account_number", "government_id")
        joined = " ".join(ids).lower()
        for needle in blocked:
            self.assertNotIn(needle, joined)
        lease = next(field for field in schema["fields"] if field["id"] == "lease_term")
        self.assertEqual(lease["options"], ["12 Months", "6 Months", "Month-to-Month"])
        self.assertEqual(lease["default"], "12 Months")
        self.assertEqual(next(field for field in schema["fields"] if field["id"] == "eviction")["default"], "no")
        sections = []
        for field in schema["fields"]:
            if field.get("section") and field["section"] not in sections:
                sections.append(field["section"])
        self.assertEqual(
            sections,
            [
                "Applicant Information",
                "Lease Preferences",
                "Employment & Income",
                "Rental History",
                "Household & Pets",
                "Emergency Contact & Personal Reference",
                "Background Questions",
                "Terms & Confirmation",
            ],
        )

        token = self.login()
        house_id = self._publish_house(title="Hightower House", address="88 Pine St", city="Tampa")
        missing_terms = self.client.post(
            "/api/applications",
            json=self._default_application_answers(house_id=house_id, terms_accepted=""),
        )
        self.assertEqual(missing_terms.status_code, 400)
        submitted = self.client.post(
            "/api/applications",
            json=self._default_application_answers(
                first_name="Mina",
                last_name="Patel",
                email="mina.hightower@example.com",
                phone="813-555-0144",
                house_id=house_id,
                pets="One cat, 9 lb",
                employer="Harbor Studio",
                monthly_income="$4,200.00",
            ),
        )
        self.assertEqual(submitted.status_code, 201, submitted.get_json())
        app_id = submitted.get_json()["id"]
        listed = self.client.get("/api/admin/applications", headers=self.auth(token)).get_json()["applications"]
        application = next(item for item in listed if item["id"] == app_id)
        self.assertEqual(application["full_name"], "Mina Patel")
        self.assertEqual(application["email"], "mina.hightower@example.com")
        self.assertEqual(application["phone"], "813-555-0144")
        self.assertEqual(application["move_in_date"], "2026-03-01")
        self.assertEqual(application["lease_term"], "12 Months")
        self.assertEqual(application["pets_details"], "One cat, 9 lb")
        self.assertEqual(application["employment"], "Harbor Studio")
        self.assertIn("Carmel-by-the-Sea", application["current_address"])
        pdf = self.client.get(f"/api/admin/applications/{app_id}/pdf", headers=self.auth(token))
        self.assertEqual(pdf.status_code, 200)
        self.assertTrue(pdf.data.startswith(b"%PDF-"))
        self.assertGreater(len(pdf.data), 500)

        custom = self._custom_application_schema()
        saved = self.client.put("/api/admin/application-form", headers=self.auth(token), json={"schema": custom})
        self.assertEqual(saved.status_code, 200)
        legacy_full_name = self.client.post(
            "/api/applications",
            data={
                "answers": json.dumps(
                    {
                        "full_name": "Owen Brooks",
                        "email": "owen@example.com",
                        "about": "Relocating for work.",
                        "occupants": "1",
                        "move_in_date": "2026-06-15",
                        "has_pets": "no",
                        "lease_term": "Flexible",
                        "contact_pref": "Phone",
                        "amenities": ["Laundry"],
                        "phone": "510-555-0199",
                    }
                ),
                "file__income_docs": (io.BytesIO(TINY_PNG), "paystub.png"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(legacy_full_name.status_code, 201, legacy_full_name.get_json())
        legacy_id = legacy_full_name.get_json()["id"]
        legacy_app = self.client.get(f"/api/admin/applications/{legacy_id}", headers=self.auth(token)).get_json()["application"]
        self.assertEqual(legacy_app["full_name"], "Owen Brooks")

        reset = self.client.post(
            "/api/admin/application-form",
            headers=self.auth(token),
            json={"reset": True},
        )
        self.assertEqual(reset.status_code, 200)
        reset_ids = [field["id"] for field in reset.get_json()["schema"]["fields"]]
        self.assertIn("first_name", reset_ids)
        self.assertNotIn("full_name", reset_ids)

        legacy_schema = {
            "title": "Rental application",
            "intro": "Tell us about the home you want and how to reach you.",
            "fields": [
                {"id": "full_name", "type": "short_text", "label": "Full name", "required": True},
                {"id": "email", "type": "short_text", "label": "Email", "required": True},
                {"id": "phone", "type": "short_text", "label": "Phone", "required": True},
                {"id": "house_id", "type": "dropdown", "label": "Home", "options_source": "houses"},
                {"id": "move_in_date", "type": "date", "label": "Desired move-in date"},
                {
                    "id": "lease_term",
                    "type": "dropdown",
                    "label": "Lease term",
                    "options": ["12 months", "Month-to-month", "6 months", "Flexible"],
                },
                {"id": "occupants", "type": "number", "label": "Occupants", "min": 1},
                {"id": "pets_details", "type": "short_text", "label": "Pets"},
                {"id": "employment", "type": "short_text", "label": "Employment"},
                {"id": "monthly_income", "type": "short_text", "label": "Monthly income"},
                {"id": "current_address", "type": "short_text", "label": "Current city / address"},
                {"id": "notes", "type": "long_text", "label": "Additional notes"},
            ],
        }
        conn = sqlite3.connect(self.app.config["DATABASE"])
        conn.execute(
            "UPDATE application_form_schema SET schema_json = ? WHERE id = 1",
            (json.dumps(legacy_schema),),
        )
        conn.commit()
        conn.close()
        migrated = self.client.get("/api/application-form").get_json()["schema"]
        migrated_ids = [field["id"] for field in migrated["fields"]]
        self.assertIn("first_name", migrated_ids)
        self.assertNotIn("notes", migrated_ids)

        customized = dict(legacy_schema)
        customized["fields"] = list(legacy_schema["fields"]) + [
            {"id": "favorite_color", "type": "short_text", "label": "Favorite color"}
        ]
        conn = sqlite3.connect(self.app.config["DATABASE"])
        conn.execute(
            "UPDATE application_form_schema SET schema_json = ? WHERE id = 1",
            (json.dumps(customized),),
        )
        conn.commit()
        conn.close()
        kept = self.client.get("/api/application-form").get_json()["schema"]
        kept_ids = [field["id"] for field in kept["fields"]]
        self.assertIn("full_name", kept_ids)
        self.assertIn("favorite_color", kept_ids)
        self.assertNotIn("first_name", kept_ids)

    def _quota_error(self, req):
        from urllib.error import HTTPError

        raise HTTPError(
            req.full_url,
            429,
            "Too Many Requests",
            hdrs=None,
            fp=io.BytesIO(
                b'{"error":{"code":429,"message":"You exceeded your current quota.","status":"RESOURCE_EXHAUSTED"}}'
            ),
        )

    def _gemini_key_from_request(self, req):
        return req.headers.get("X-goog-api-key") or req.headers.get("x-goog-api-key")

    def _replace_seeded_keys(self, token, keys):
        listed = self.client.get("/api/admin/gemini-keys", headers=self.auth(token)).get_json()["keys"]
        created = []
        for index, api_key in enumerate(keys):
            res = self.client.post(
                "/api/admin/gemini-keys",
                headers=self.auth(token),
                json={"api_key": api_key, "label": f"Key {index + 1}", "set_active": index == 0},
            )
            self.assertEqual(res.status_code, 201, res.get_json())
            created.append(res.get_json()["key"])
        for item in listed:
            deleted = self.client.delete(f"/api/admin/gemini-keys/{item['id']}", headers=self.auth(token))
            self.assertEqual(deleted.status_code, 200, deleted.get_json())
        remaining = self.client.get("/api/admin/gemini-keys", headers=self.auth(token)).get_json()["keys"]
        self.assertEqual([item["masked_key"][-4:] for item in remaining], [key[-4:] for key in keys])
        self.client.put(
            f"/api/admin/gemini-keys/{remaining[0]['id']}/activate",
            headers=self.auth(token),
            json={"clear_quota": True},
        )
        return remaining

    def test_gemini_keys_auto_seed_from_env(self):
        token = self.login()
        listed = self.client.get("/api/admin/gemini-keys", headers=self.auth(token))
        self.assertEqual(listed.status_code, 200)
        keys = listed.get_json()["keys"]
        self.assertEqual(len(keys), 1)
        self.assertTrue(keys[0]["is_active"])
        self.assertEqual(keys[0]["masked_key"], "test…-key")
        blob = json.dumps(listed.get_json())
        self.assertNotIn("test-gemini-key", blob)
        self.assertNotIn("api_key", keys[0])

        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name)
        multi = create_app(
            {
                "TESTING": True,
                "DATA_DIR": root / "data",
                "UPLOAD_DIR": root / "uploads",
                "DATABASE": root / "data" / "pcr.db",
                "SECRET_KEY": "test-secret-key",
                "ADMIN_PASSWORD": "test-admin-password",
                "GEMINI_API_KEY": "",
                "GEMINI_API_KEYS": "TEST_KEY_ONE_1234, TEST_KEY_TWO_5678",
                "GEMINI_PACE_SECONDS": 0,
            }
        )
        client = multi.test_client()
        login = client.post("/api/admin/login", json={"password": "test-admin-password"})
        headers = {"Authorization": "Bearer " + login.get_json()["token"]}
        seeded = client.get("/api/admin/gemini-keys", headers=headers).get_json()["keys"]
        self.assertEqual([item["masked_key"] for item in seeded], ["TEST…1234", "TEST…5678"])
        self.assertTrue(seeded[0]["is_active"])
        self.assertFalse(seeded[1]["is_active"])
        self.assertNotIn("TEST_KEY_ONE_1234", json.dumps(seeded))
        tmp.cleanup()

    def test_gemini_keys_admin_crud_masking_and_auth(self):
        denied = self.client.get("/api/admin/gemini-keys")
        self.assertEqual(denied.status_code, 401)
        token = self.login()
        added = self.client.post(
            "/api/admin/gemini-keys",
            headers=self.auth(token),
            json={"api_key": "  TEST_KEY_ONE_1234  ", "label": "Backup", "set_active": False},
        )
        self.assertEqual(added.status_code, 201, added.get_json())
        payload = added.get_json()
        self.assertEqual(payload["key"]["masked_key"], "TEST…1234")
        self.assertEqual(payload["key"]["label"], "Backup")
        self.assertNotIn("TEST_KEY_ONE_1234", json.dumps(payload))
        duplicate = self.client.post(
            "/api/admin/gemini-keys",
            headers=self.auth(token),
            json={"api_key": "TEST_KEY_ONE_1234"},
        )
        self.assertEqual(duplicate.status_code, 400)
        empty = self.client.post(
            "/api/admin/gemini-keys",
            headers=self.auth(token),
            json={"api_key": "   "},
        )
        self.assertEqual(empty.status_code, 400)
        second = self.client.post(
            "/api/admin/gemini-keys",
            headers=self.auth(token),
            json={"api_key": "TEST_KEY_TWO_5678", "label": "Key 2", "set_active": True},
        )
        self.assertEqual(second.status_code, 201)
        keys = self.client.get("/api/admin/gemini-keys", headers=self.auth(token)).get_json()["keys"]
        active = [item for item in keys if item["is_active"]]
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["masked_key"], "TEST…5678")
        ids = [item["id"] for item in keys]
        reordered = self.client.put(
            "/api/admin/gemini-keys/reorder",
            headers=self.auth(token),
            json={"ids": list(reversed(ids))},
        )
        self.assertEqual(reordered.status_code, 200)
        self.assertEqual([item["id"] for item in reordered.get_json()["keys"]], list(reversed(ids)))
        activate = self.client.patch(
            f"/api/admin/gemini-keys/{ids[0]}/activate",
            headers=self.auth(token),
            json={},
        )
        self.assertEqual(activate.status_code, 200)
        self.assertTrue(activate.get_json()["key"]["is_active"])
        deleted = self.client.delete(f"/api/admin/gemini-keys/{ids[0]}", headers=self.auth(token))
        self.assertEqual(deleted.status_code, 200)
        remaining = deleted.get_json()["keys"]
        self.assertTrue(any(item["is_active"] for item in remaining))
        self.assertNotIn("TEST_KEY_TWO_5678", json.dumps(remaining))
        unauth_add = self.client.post("/api/admin/gemini-keys", json={"api_key": "TEST_KEY_THREE_9012"})
        self.assertEqual(unauth_add.status_code, 401)
        conn = sqlite3.connect(self.app.config["DATABASE"])
        stored = [row[0] for row in conn.execute("SELECT api_key FROM gemini_api_keys").fetchall()]
        conn.close()
        self.assertIn("TEST_KEY_TWO_5678", stored)

    def test_gemini_sticky_quota_fallback(self):
        token = self.login()
        self._replace_seeded_keys(token, ["TEST_KEY_ONE_1234", "TEST_KEY_TWO_5678"])
        listing = self._listing("100 Main St, Sacramento, CA")
        listing["photo_urls"] = []
        used = []

        def fake_urlopen(req, timeout=10):
            key = self._gemini_key_from_request(req)
            used.append(key)
            if key == "TEST_KEY_ONE_1234":
                self._quota_error(req)
            self.assertEqual(key, "TEST_KEY_TWO_5678")
            return FakeResponse(gemini_body(listing))

        with patch("app.urlopen", side_effect=fake_urlopen):
            first = self.client.post(
                "/api/admin/lookup",
                headers=self.auth(token),
                json={"address": "100 Main St, Sacramento, CA"},
            )
        self.assertEqual(first.status_code, 201, first.get_json())
        self.assertEqual(used[0], "TEST_KEY_ONE_1234")
        self.assertIn("TEST_KEY_TWO_5678", used)
        keys = self.client.get("/api/admin/gemini-keys", headers=self.auth(token)).get_json()["keys"]
        active = next(item for item in keys if item["is_active"])
        self.assertEqual(active["masked_key"], "TEST…5678")
        exhausted = next(item for item in keys if item["masked_key"] == "TEST…1234")
        self.assertTrue(exhausted["quota_exhausted_at"])

        used.clear()
        with patch("app.urlopen", side_effect=fake_urlopen):
            second = self.client.post(
                "/api/admin/lookup",
                headers=self.auth(token),
                json={"address": "200 Capitol Mall, Sacramento, CA"},
            )
        self.assertEqual(second.status_code, 201, second.get_json())
        self.assertTrue(used)
        self.assertTrue(all(key == "TEST_KEY_TWO_5678" for key in used))
        self.assertNotIn("TEST_KEY_ONE_1234", used)

    def test_gemini_chained_quota_fallback_keeps_last_success(self):
        token = self.login()
        self._replace_seeded_keys(
            token,
            ["TEST_KEY_ONE_1234", "TEST_KEY_TWO_5678", "TEST_KEY_THREE_9012"],
        )
        listing = self._listing("100 Main St, Sacramento, CA")
        listing["photo_urls"] = []
        used = []

        def fake_urlopen(req, timeout=10):
            key = self._gemini_key_from_request(req)
            used.append(key)
            if key in {"TEST_KEY_ONE_1234", "TEST_KEY_TWO_5678"}:
                self._quota_error(req)
            self.assertEqual(key, "TEST_KEY_THREE_9012")
            return FakeResponse(gemini_body(listing))

        with patch("app.urlopen", side_effect=fake_urlopen):
            res = self.client.post(
                "/api/admin/lookup",
                headers=self.auth(token),
                json={"address": "100 Main St, Sacramento, CA"},
            )
        self.assertEqual(res.status_code, 201, res.get_json())
        self.assertEqual(used[0], "TEST_KEY_ONE_1234")
        self.assertIn("TEST_KEY_TWO_5678", used)
        self.assertIn("TEST_KEY_THREE_9012", used)
        keys = self.client.get("/api/admin/gemini-keys", headers=self.auth(token)).get_json()["keys"]
        active = next(item for item in keys if item["is_active"])
        self.assertEqual(active["masked_key"], "TEST…9012")

    def test_gemini_all_keys_quota_exhausted(self):
        token = self.login()
        self._replace_seeded_keys(token, ["TEST_KEY_ONE_1234", "TEST_KEY_TWO_5678"])
        used = []

        def fake_urlopen(req, timeout=10):
            used.append(self._gemini_key_from_request(req))
            self._quota_error(req)

        with patch("app.urlopen", side_effect=fake_urlopen):
            with self.assertLogs("openporch", level="WARNING") as captured:
                res = self.client.post(
                    "/api/admin/lookup",
                    headers=self.auth(token),
                    json={"address": "100 Main St, Sacramento, CA"},
                )
        self.assertEqual(res.status_code, 502)
        payload = res.get_json()
        self.assertIn("All configured Gemini API keys reached their quota limit", payload["error"])
        self.assertEqual(set(used), {"TEST_KEY_ONE_1234", "TEST_KEY_TWO_5678"})
        self.assertLessEqual(len(used), 4)
        blob = "\n".join(captured.output) + json.dumps(payload)
        self.assertNotIn("TEST_KEY_ONE_1234", blob)
        self.assertNotIn("TEST_KEY_TWO_5678", blob)

    def test_gemini_non_quota_error_does_not_rotate_keys(self):
        token = self.login()
        self._replace_seeded_keys(token, ["TEST_KEY_ONE_1234", "TEST_KEY_TWO_5678"])
        used = []

        def fake_urlopen(req, timeout=10):
            from urllib.error import HTTPError

            used.append(self._gemini_key_from_request(req))
            raise HTTPError(
                req.full_url,
                503,
                "unavailable",
                hdrs=None,
                fp=io.BytesIO(b'{"error":{"message":"The model is overloaded."}}'),
            )

        with patch("app.urlopen", side_effect=fake_urlopen):
            res = self.client.post(
                "/api/admin/lookup",
                headers=self.auth(token),
                json={"address": "100 Main St, Sacramento, CA"},
            )
        self.assertEqual(res.status_code, 502)
        self.assertTrue(used)
        self.assertTrue(all(key == "TEST_KEY_ONE_1234" for key in used))
        keys = self.client.get("/api/admin/gemini-keys", headers=self.auth(token)).get_json()["keys"]
        active = next(item for item in keys if item["is_active"])
        self.assertEqual(active["masked_key"], "TEST…1234")

    def _enable_auto_price_review(self, token, **overrides):
        payload = {
            "auto_price_review_enabled": "1",
            "auto_price_review_mode": "subtract",
            "auto_price_review_step": "50",
            "auto_price_review_min": "50",
            "auto_price_review_max": "200",
        }
        payload.update(overrides)
        res = self.client.put("/api/admin/site-settings", headers=self.auth(token), json=payload)
        self.assertEqual(res.status_code, 200, res.get_json())
        return res.get_json()["settings"]

    def test_auto_price_review_settings_defaults_save_and_validation(self):
        public = self.client.get("/api/settings").get_json()["settings"]
        self.assertNotIn("auto_price_review_enabled", public)
        site = self.client.get("/api/site-settings").get_json()["settings"]
        self.assertNotIn("auto_price_review_enabled", site)

        denied = self.client.put("/api/admin/site-settings", json={"auto_price_review_enabled": "1"})
        self.assertEqual(denied.status_code, 401)
        denied_get = self.client.get("/api/admin/site-settings")
        self.assertEqual(denied_get.status_code, 401)

        token = self.login()
        admin = self.client.get("/api/admin/settings", headers=self.auth(token)).get_json()["settings"]
        self.assertEqual(admin["auto_price_review_enabled"], "0")
        self.assertEqual(admin["auto_price_review_mode"], "subtract")
        self.assertEqual(admin["auto_price_review_step"], "50")
        self.assertEqual(admin["auto_price_review_min"], "50")
        self.assertEqual(admin["auto_price_review_max"], "200")
        self.assertEqual(admin["auto_price_review_floor_min"], "1800")
        self.assertEqual(admin["auto_price_review_floor_max"], "1950")
        admin_site = self.client.get("/api/admin/site-settings", headers=self.auth(token)).get_json()["settings"]
        self.assertEqual(admin_site["auto_price_review_enabled"], "0")
        self.assertEqual(admin_site["website_theme"], "default")

        saved = self._enable_auto_price_review(
            token,
            auto_price_review_mode="add",
            auto_price_review_step="100",
            auto_price_review_min="100",
            auto_price_review_max="300",
        )
        self.assertEqual(saved["auto_price_review_enabled"], "1")
        self.assertEqual(saved["auto_price_review_mode"], "add")
        self.assertEqual(saved["auto_price_review_step"], "100")
        self.assertEqual(saved["auto_price_review_min"], "100")
        self.assertEqual(saved["auto_price_review_max"], "300")
        reread = self.client.get("/api/admin/settings", headers=self.auth(token)).get_json()["settings"]
        self.assertEqual(reread["auto_price_review_mode"], "add")
        self.assertEqual(reread["auto_price_review_max"], "300")

        via_admin_settings = self.client.put(
            "/api/admin/settings",
            headers=self.auth(token),
            json={"auto_price_review_enabled": False, "auto_price_review_mode": "subtract"},
        )
        self.assertEqual(via_admin_settings.status_code, 200, via_admin_settings.get_json())
        self.assertEqual(via_admin_settings.get_json()["settings"]["auto_price_review_enabled"], "0")
        self.assertEqual(via_admin_settings.get_json()["settings"]["auto_price_review_mode"], "subtract")
        self.assertEqual(via_admin_settings.get_json()["settings"]["auto_price_review_step"], "100")

        invalid_mode = self.client.put(
            "/api/admin/site-settings",
            headers=self.auth(token),
            json={"auto_price_review_mode": "multiply"},
        )
        self.assertEqual(invalid_mode.status_code, 400)
        self.assertIn("auto_price_review_mode", invalid_mode.get_json()["error"])

        invalid_step = self.client.put(
            "/api/admin/settings",
            headers=self.auth(token),
            json={"auto_price_review_step": 25},
        )
        self.assertEqual(invalid_step.status_code, 400)
        self.assertIn("auto_price_review_step", invalid_step.get_json()["error"])

        invalid_range = self.client.put(
            "/api/admin/site-settings",
            headers=self.auth(token),
            json={"auto_price_review_min": 400, "auto_price_review_max": 200},
        )
        self.assertEqual(invalid_range.status_code, 400)
        self.assertIn("auto_price_review_max", invalid_range.get_json()["error"])

        unaligned = self.client.put(
            "/api/admin/site-settings",
            headers=self.auth(token),
            json={"auto_price_review_step": 100, "auto_price_review_min": 50, "auto_price_review_max": 200},
        )
        self.assertEqual(unaligned.status_code, 400)

        still = self.client.get("/api/admin/settings", headers=self.auth(token)).get_json()["settings"]
        self.assertEqual(still["auto_price_review_step"], "100")
        self.assertEqual(still["auto_price_review_min"], "100")
        self.assertEqual(still["auto_price_review_max"], "300")

    def test_auto_price_review_random_amounts_are_clean_steps(self):
        self.assertEqual(auto_price_review_amounts(50, 50, 200), [50, 100, 150, 200])
        self.assertEqual(auto_price_review_amounts(100, 100, 300), [100, 200, 300])
        seen_fifty = set()
        seen_hundred = set()
        for _ in range(250):
            fifty = pick_auto_price_review_amount(50, 50, 200)
            hundred = pick_auto_price_review_amount(100, 100, 400)
            self.assertIn(fifty, {50, 100, 150, 200})
            self.assertEqual(fifty % 50, 0)
            self.assertGreaterEqual(fifty, 50)
            self.assertLessEqual(fifty, 200)
            self.assertIn(hundred, {100, 200, 300, 400})
            self.assertEqual(hundred % 100, 0)
            seen_fifty.add(fifty)
            seen_hundred.add(hundred)
        self.assertGreaterEqual(len(seen_fifty), 2)
        self.assertGreaterEqual(len(seen_hundred), 2)

        skipped = apply_auto_price_review(2400, {"auto_price_review_enabled": "0"})
        self.assertIsNone(skipped)
        with patch("price_review.random.choice", return_value=150):
            subtracted = apply_auto_price_review(
                2400,
                {
                    "auto_price_review_enabled": "1",
                    "auto_price_review_mode": "subtract",
                    "auto_price_review_step": "50",
                    "auto_price_review_min": "50",
                    "auto_price_review_max": "200",
                },
            )
        self.assertEqual(subtracted["rent_price"], 2250)
        self.assertEqual(subtracted["price_review_adjustment"], -150)
        floored = apply_auto_price_review(
            80,
            {
                "auto_price_review_enabled": "1",
                "auto_price_review_mode": "subtract",
                "auto_price_review_step": "50",
                "auto_price_review_min": "50",
                "auto_price_review_max": "50",
            },
        )
        self.assertIn(floored["rent_price"], {1800, 1850, 1900, 1950})
        self.assertEqual(floored["price_review_base_rent"], 80)
        self.assertEqual(floored["price_review_adjustment"], floored["rent_price"] - 80)
        tiny = apply_auto_price_review(
            40,
            {
                "auto_price_review_enabled": "1",
                "auto_price_review_mode": "subtract",
                "auto_price_review_step": "50",
                "auto_price_review_min": "50",
                "auto_price_review_max": "50",
            },
        )
        self.assertIn(tiny["rent_price"], {1800, 1850, 1900, 1950})
        self.assertGreater(tiny["rent_price"], 0)

    def test_auto_price_review_applies_once_on_create_import_and_lookup(self):
        token = self.login()
        self._enable_auto_price_review(token)

        with patch("price_review.random.choice", return_value=150):
            created = self.client.post(
                "/api/admin/houses",
                headers=self.auth(token),
                json={
                    "title": "Reviewed bungalow",
                    "address": "10 Review St",
                    "city": "Oakland",
                    "rent_price": 2400,
                    "status": "pending",
                    "rent_comparisons": [{"source": "Zillow", "price": 2500}],
                },
            )
        self.assertEqual(created.status_code, 201, created.get_json())
        house = created.get_json()["house"]
        self.assertEqual(house["rent_price"], 2250)
        self.assertEqual(house["price_review_base_rent"], 2400)
        self.assertEqual(house["price_review_adjustment"], -150)
        self.assertTrue(house["price_review_applied"])
        self.assertEqual(house["rent_comparisons"], [{"source": "Zillow", "price": 2500}])
        house_id = house["id"]

        edited = self.client.put(
            f"/api/admin/houses/{house_id}",
            headers=self.auth(token),
            json={"rent_price": 2300},
        )
        self.assertEqual(edited.status_code, 200, edited.get_json())
        self.assertEqual(edited.get_json()["house"]["rent_price"], 2300)
        self.assertEqual(edited.get_json()["house"]["price_review_base_rent"], 2400)
        self.assertEqual(edited.get_json()["house"]["price_review_adjustment"], -150)

        approved = self.client.post(
            f"/api/admin/houses/{house_id}/approve",
            headers=self.auth(token),
            json={"publish": True},
        )
        self.assertEqual(approved.status_code, 200, approved.get_json())
        public_house = self.client.get(f"/api/houses/{house_id}").get_json()["house"]
        self.assertEqual(public_house["rent_price"], 2300)
        self.assertNotIn("price_review_adjustment", public_house)
        self.assertEqual(public_house["rent_comparisons"], [{"source": "Zillow", "price": 2500}])

        report = self._report([
            self._report_property(
                1,
                "20 Import Ave, Sacramento, CA",
                "Sacramento",
                "95814",
                rent="$3,600",
                extras={"OTHER_SITE_RENT_PRICES": "Zillow: $3,450/mo | Apartments.com: $3,400/mo"},
            )
        ])
        with patch("price_review.random.choice", return_value=100):
            imported = self.client.post(
                "/api/admin/import",
                headers=self.auth(token),
                json={"text": report, "status": "pending"},
            )
        self.assertEqual(imported.status_code, 201, imported.get_json())
        imported_house = imported.get_json()["created"][0]["house"]
        self.assertEqual(imported_house["price_review_base_rent"], 3600)
        self.assertEqual(imported_house["rent_price"], 3500)
        self.assertEqual(imported_house["deposit"], 3500)
        self.assertEqual(imported_house["price_review_adjustment"], -100)
        self.assertEqual([item["price"] for item in imported_house["rent_comparisons"]], [3450, 3400])

        lookup_report = self._report([
            self._report_property(
                1,
                "30 Lookup Ln, Sacramento, CA",
                "Sacramento",
                "95814",
                rent="$2,800",
                extras={"OTHER_SITE_RENT_PRICES": "Redfin: $2,700/mo | Zillow: $2,750/mo"},
            )
        ])

        def fake_urlopen(req, timeout=10):
            url = req.full_url if hasattr(req, "full_url") else req.get_full_url()
            if "generativelanguage.googleapis.com" in url:
                return FakeResponse(
                    {
                        "candidates": [
                            {
                                "finishReason": "STOP",
                                "content": {"parts": [{"text": lookup_report}]},
                            }
                        ]
                    }
                )
            raise OSError("blocked")

        with patch("app.urlopen", side_effect=fake_urlopen), patch("price_review.random.choice", return_value=50):
            lookup = self.client.post(
                "/api/admin/lookup",
                headers=self.auth(token),
                json={"address": "30 Lookup Ln, Sacramento, CA"},
            )
        self.assertEqual(lookup.status_code, 201, lookup.get_json())
        lookup_house = lookup.get_json()["house"]
        self.assertEqual(lookup_house["price_review_base_rent"], 2800)
        self.assertEqual(lookup_house["rent_price"], 2750)
        self.assertEqual(lookup_house["deposit"], 2750)
        self.assertEqual(lookup_house["price_review_adjustment"], -50)
        self.assertEqual([item["price"] for item in lookup_house["rent_comparisons"]], [2700, 2750])

        with patch("price_review.random.choice", side_effect=[50, 1850]):
            small = self.client.post(
                "/api/admin/houses",
                headers=self.auth(token),
                json={"title": "Small rent", "address": "50 Floor St", "city": "Fresno", "rent_price": 40, "status": "pending"},
            )
        self.assertEqual(small.status_code, 201, small.get_json())
        self.assertEqual(small.get_json()["house"]["rent_price"], 1850)
        self.assertEqual(small.get_json()["house"]["deposit"], 1850)
        self.assertEqual(small.get_json()["house"]["price_review_base_rent"], 40)
        self.assertEqual(small.get_json()["house"]["price_review_adjustment"], 1810)

        self._enable_auto_price_review(token, auto_price_review_mode="add", auto_price_review_min="100", auto_price_review_max="100")
        with patch("price_review.random.choice", return_value=100):
            added = self.client.post(
                "/api/admin/houses",
                headers=self.auth(token),
                json={"title": "Added rent", "address": "40 Add St", "city": "San Jose", "rent_price": 2200, "status": "pending"},
            )
        self.assertEqual(added.status_code, 201, added.get_json())
        added_house = added.get_json()["house"]
        self.assertEqual(added_house["rent_price"], 2300)
        self.assertEqual(added_house["price_review_adjustment"], 100)
        self.assertEqual(added_house["price_review_base_rent"], 2200)

        disabled = self.client.put(
            "/api/admin/site-settings",
            headers=self.auth(token),
            json={"auto_price_review_enabled": "0"},
        )
        self.assertEqual(disabled.status_code, 200)
        unchanged = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={"title": "Unchanged rent", "address": "60 Keep St", "city": "Napa", "rent_price": 2400, "status": "pending"},
        )
        self.assertEqual(unchanged.status_code, 201, unchanged.get_json())
        unchanged_house = unchanged.get_json()["house"]
        self.assertEqual(unchanged_house["rent_price"], 2400)
        self.assertIsNone(unchanged_house["price_review_adjustment"])
        self.assertFalse(unchanged_house["price_review_applied"])

        pending_ids = [
            imported_house["id"],
            lookup_house["id"],
            added_house["id"],
        ]
        bulk = self.client.post(
            "/api/admin/houses/bulk-approve",
            headers=self.auth(token),
            json={"ids": pending_ids, "publish": False},
        )
        self.assertEqual(bulk.status_code, 200, bulk.get_json())
        after_bulk = self.client.get(f"/api/admin/houses/{imported_house['id']}", headers=self.auth(token)).get_json()["house"]
        self.assertEqual(after_bulk["rent_price"], 3500)
        self.assertEqual(after_bulk["price_review_adjustment"], -100)

    def test_duplicate_address_normalization_and_checker(self):
        self.assertEqual(
            normalize_address_text("  123  Main Street, Oakland, CA. "),
            "123 main st oakland ca",
        )
        self.assertEqual(normalize_address_text("88 Willow Ave."), normalize_address_text("88 willow avenue"))
        self.assertTrue(
            fingerprints_match(
                house_fingerprint({"address": "123 Main Street", "city": "Oakland", "zip_code": "94611"}),
                house_fingerprint({"address": "123  main st.", "city": "Oakland", "zip_code": "94611"}),
            )
        )
        self.assertTrue(
            fingerprints_match(
                house_fingerprint({"address": "50 Oak Road, San Jose, CA 95112"}),
                house_fingerprint({"address": "50 Oak Rd", "city": "San Jose", "zip_code": "95112"}),
            )
        )
        self.assertFalse(
            fingerprints_match(
                house_fingerprint({"address": "50 Oak Rd", "city": "San Jose"}),
                house_fingerprint({"address": "50 Oak Rd", "city": "Oakland"}),
            )
        )

        denied = self.client.get("/api/admin/houses/check-duplicate?address=123%20Main%20St")
        self.assertEqual(denied.status_code, 401)
        denied_public = self.client.post("/api/houses/check-duplicate", json={"address": "123 Main St"})
        self.assertEqual(denied_public.status_code, 401)

        token = self.login()
        listed = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={
                "title": "Listed willow",
                "address": "88 Willow Street",
                "city": "San Jose",
                "zip_code": "95112",
                "status": "delisted",
            },
        )
        self.assertEqual(listed.status_code, 201, listed.get_json())
        listed_id = listed.get_json()["house"]["id"]
        pending = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={
                "title": "Pending oak",
                "address": "50 Oak Rd",
                "city": "San Jose",
                "zip_code": "95112",
                "status": "pending",
            },
        )
        self.assertEqual(pending.status_code, 201, pending.get_json())

        house_list = self.client.get(
            "/api/admin/houses/check-duplicate?address=88%20willow%20st.%2C%20San%20Jose%2C%20CA%2095112",
            headers=self.auth(token),
        )
        self.assertEqual(house_list.status_code, 200, house_list.get_json())
        house_list_data = house_list.get_json()
        self.assertTrue(house_list_data["is_duplicate"])
        self.assertEqual(house_list_data["matches"][0]["id"], listed_id)
        self.assertEqual(house_list_data["matches"][0]["list_name"], "House List")
        self.assertIn("House List", house_list_data["duplicate_warning"])
        self.assertIn("already exists in the House List", house_list_data["duplicate_warning"])

        review_list = self.client.post(
            "/api/houses/check-duplicate",
            headers=self.auth(token),
            json={"address": "50 Oak Road, San Jose, CA"},
        )
        self.assertEqual(review_list.status_code, 200, review_list.get_json())
        review_data = review_list.get_json()
        self.assertTrue(review_data["is_duplicate"])
        self.assertEqual(review_data["matches"][0]["list_name"], "Review List")
        self.assertIn("Review List", review_data["duplicate_warning"])

        missing = self.client.post(
            "/api/admin/houses/check-duplicate",
            headers=self.auth(token),
            json={"address": "999 Unique Blvd, Fresno, CA"},
        )
        self.assertEqual(missing.status_code, 200, missing.get_json())
        self.assertFalse(missing.get_json()["is_duplicate"])
        self.assertEqual(missing.get_json()["matches"], [])

        batch = self.client.post(
            "/api/admin/houses/check-duplicate",
            headers=self.auth(token),
            json={"addresses": ["88 Willow St", "12 New Ct, Napa, CA", "12 New Court, Napa, CA"]},
        )
        self.assertEqual(batch.status_code, 200, batch.get_json())
        batch_data = batch.get_json()
        self.assertTrue(batch_data["is_duplicate"])
        self.assertTrue(batch_data["results"][0]["is_duplicate"])
        self.assertEqual(batch_data["results"][0]["matches"][0]["list_name"], "House List")
        self.assertFalse(batch_data["results"][1]["is_duplicate"])
        self.assertTrue(batch_data["results"][2]["is_duplicate"])
        self.assertEqual(batch_data["results"][2]["matches"][0]["list_name"], "this batch")
        self.assertIn("this batch", batch_data["results"][2]["duplicate_warning"])

        created = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={
                "title": "Duplicate willow",
                "address": "88 Willow St.",
                "city": "San Jose",
                "zip_code": "95112",
                "status": "pending",
            },
        )
        self.assertEqual(created.status_code, 201, created.get_json())
        self.assertTrue(created.get_json()["is_duplicate"])
        self.assertEqual(created.get_json()["matches"][0]["list_name"], "House List")
        pending_dup = self.client.get(
            "/api/admin/houses/" + created.get_json()["house"]["id"],
            headers=self.auth(token),
        ).get_json()["house"]
        self.assertTrue(pending_dup["is_duplicate"])
        self.assertIn("House List", pending_dup["duplicate_lists"])

        report = self._report([
            self._report_property(1, "50 Oak Road, San Jose, CA", "San Jose", "95112"),
            self._report_property(2, "50 Oak Rd, San Jose, CA", "San Jose", "95112"),
        ])
        imported = self.client.post(
            "/api/admin/import",
            headers=self.auth(token),
            json={"text": report, "status": "pending"},
        )
        self.assertEqual(imported.status_code, 201, imported.get_json())
        imported_data = imported.get_json()
        self.assertTrue(imported_data["is_duplicate"])
        self.assertTrue(imported_data["created"][0]["is_duplicate"])
        self.assertEqual(imported_data["created"][0]["matches"][0]["list_name"], "Review List")
        self.assertTrue(imported_data["created"][1]["is_duplicate"])

        lookup_report = self._report([
            self._report_property(1, "88 Willow Street, San Jose, CA", "San Jose", "95112")
        ])

        def fake_urlopen(req, timeout=10):
            url = req.full_url if hasattr(req, "full_url") else req.get_full_url()
            if "generativelanguage.googleapis.com" in url:
                return FakeResponse(
                    {
                        "candidates": [
                            {
                                "finishReason": "STOP",
                                "content": {"parts": [{"text": lookup_report}]},
                            }
                        ]
                    }
                )
            raise OSError("blocked")

        with patch("app.urlopen", side_effect=fake_urlopen):
            lookup = self.client.post(
                "/api/admin/lookup",
                headers=self.auth(token),
                json={"address": "88 Willow Street, San Jose, CA"},
            )
        self.assertEqual(lookup.status_code, 201, lookup.get_json())
        self.assertTrue(lookup.get_json()["is_duplicate"])
        self.assertEqual(lookup.get_json()["matches"][0]["list_name"], "House List")
        self.assertIn("House List", lookup.get_json()["duplicate_warning"])

    def test_clean_share_urls_never_include_html(self):
        token = self.login()
        created = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={"title": "Clean URL home", "address": "1 Clean St", "city": "Napa", "rent_price": 2100, "status": "delisted"},
        )
        house_id = created.get_json()["house"]["id"]
        self.client.post(
            f"/api/admin/houses/{house_id}/status",
            headers=self.auth(token),
            json={"status": "public"},
        )
        page = self.client.get("/share/" + house_id + "?site=https://openporch.homes/index.html")
        html = page.get_data(as_text=True)
        self.assertIn("https://openporch.homes/?house=" + house_id, html)
        self.assertNotIn("index.html", html)
        self.assertNotIn("admin.html", html)

    def test_prompt_asks_for_official_rent_not_lowest_source(self):
        token = self.login()
        california = self.client.get("/api/admin/ai-prompt?state=CA", headers=self.auth(token)).get_json()
        prompt = (california.get("template") or california.get("prompt") or "").lower()
        self.assertEqual(california.get("state"), "CA")
        self.assertIn("official rent price", prompt)
        self.assertIn("typically this is zillow", prompt)
        self.assertIn("redfin", prompt)
        self.assertIn("rent.com", prompt)
        self.assertIn("primary/top real estate website", prompt)
        self.assertIn("other_site_rent_prices", prompt)
        self.assertNotIn("lowest verified monthly rent", prompt)
        self.assertNotIn("lowest source rent is official", prompt)
        self.assertNotIn("must be the lowest", prompt)
        self.assertIn("accurate image urls are a top priority", prompt)
        self.assertIn("never invent, guess, truncate", prompt)
        self.assertIn("single-source photos only", prompt)
        self.assertIn("prefer zillow first, then redfin, then rent.com", prompt)
        self.assertIn("never mix photo links from different websites", prompt)
        self.assertNotIn("amh.com", prompt)
        self.assertIn("if the lease term is not listed on the source", prompt)
        self.assertIn("1 year", prompt)
        self.assertIn("2445-e-copper-ave-fresno-ca-93730.txt", prompt)
        self.assertIn("named from the property address", prompt)
        self.assertIn("primary (first) property address", prompt)
        self.assertNotIn("save the exact output below as `california_rental_report.txt`", prompt)

        florida = self.client.get("/api/admin/ai-prompt?state=FL", headers=self.auth(token)).get_json()
        florida_prompt = (florida.get("template") or florida.get("prompt") or "").lower()
        self.assertEqual(florida.get("state"), "FL")
        self.assertIn("florida amh homes template", florida_prompt)
        self.assertIn("amh.com", florida_prompt)
        self.assertIn("amh homes", florida_prompt)
        self.assertIn("strictly for rent price comparison", florida_prompt)
        self.assertIn("never mention", florida_prompt)
        self.assertIn("american homes 4 rent", florida_prompt)
        self.assertIn("never include amh homes", florida_prompt)
        self.assertIn("3d tour link", florida_prompt)
        self.assertIn("virtual tour url", florida_prompt)
        self.assertIn("https://www.amh.com/p/<state>/<city>/<slug>", florida_prompt)
        self.assertIn("https://www.amh.com/p/fl/bradenton/10023-reagan-dairy-trail-bradenton-fl-34212--fl14840", florida_prompt)
        self.assertIn("cdn.amh.com", florida_prompt)
        self.assertNotIn("prefer zillow first, then redfin, then rent.com", florida_prompt)
        self.assertIn("never mix photo links from zillow, redfin, rent.com, or any other website", florida_prompt)
        self.assertIn("2445-e-copper-ave-fresno-ca-93730.txt", florida_prompt)

        florida_lookup = self.client.post(
            "/api/admin/ai-prompt",
            headers=self.auth(token),
            json={"address": "10023 Reagan Dairy Trail, Bradenton, FL"},
        ).get_json()
        self.assertEqual(florida_lookup.get("state"), "FL")
        self.assertIn("amh.com", florida_lookup["prompt"].lower())
        self.assertIn("10023 Reagan Dairy Trail, Bradenton, FL", florida_lookup["prompt"])

    def test_auto_price_review_floor_settings_and_fallback(self):
        token = self.login()
        admin = self.client.get("/api/admin/settings", headers=self.auth(token)).get_json()["settings"]
        self.assertEqual(admin["auto_price_review_floor_min"], "1800")
        self.assertEqual(admin["auto_price_review_floor_max"], "1950")
        self.assertEqual(auto_price_review_floor_amounts(50, 1800, 1950), [1800, 1850, 1900, 1950])
        self.assertEqual(auto_price_review_floor_amounts(100, 1800, 1950), [1800, 1900])

        saved = self.client.put(
            "/api/admin/site-settings",
            headers=self.auth(token),
            json={"auto_price_review_floor_min": 2000, "auto_price_review_floor_max": 2200},
        )
        self.assertEqual(saved.status_code, 200, saved.get_json())
        self.assertEqual(saved.get_json()["settings"]["auto_price_review_floor_min"], "2000")
        self.assertEqual(saved.get_json()["settings"]["auto_price_review_floor_max"], "2200")

        invalid_low = self.client.put(
            "/api/admin/settings",
            headers=self.auth(token),
            json={"auto_price_review_floor_min": 40, "auto_price_review_floor_max": 1950},
        )
        self.assertEqual(invalid_low.status_code, 400)
        self.assertIn("auto_price_review_floor_min", invalid_low.get_json()["error"])

        invalid_range = self.client.put(
            "/api/admin/site-settings",
            headers=self.auth(token),
            json={"auto_price_review_floor_min": 2200, "auto_price_review_floor_max": 2000},
        )
        self.assertEqual(invalid_range.status_code, 400)
        self.assertIn("auto_price_review_floor_max", invalid_range.get_json()["error"])

        no_multiple = self.client.put(
            "/api/admin/site-settings",
            headers=self.auth(token),
            json={
                "auto_price_review_step": 100,
                "auto_price_review_min": 100,
                "auto_price_review_max": 200,
                "auto_price_review_floor_min": 1810,
                "auto_price_review_floor_max": 1890,
            },
        )
        self.assertEqual(no_multiple.status_code, 400)

        still = self.client.get("/api/admin/settings", headers=self.auth(token)).get_json()["settings"]
        self.assertEqual(still["auto_price_review_floor_min"], "2000")
        self.assertEqual(still["auto_price_review_floor_max"], "2200")

        self._enable_auto_price_review(
            token,
            auto_price_review_floor_min="1800",
            auto_price_review_floor_max="1950",
        )
        seen = set()
        for _ in range(80):
            reviewed = apply_auto_price_review(
                1700,
                {
                    "auto_price_review_enabled": "1",
                    "auto_price_review_mode": "subtract",
                    "auto_price_review_step": "50",
                    "auto_price_review_min": "50",
                    "auto_price_review_max": "200",
                    "auto_price_review_floor_min": "1800",
                    "auto_price_review_floor_max": "1950",
                },
            )
            self.assertIn(reviewed["rent_price"], {1800, 1850, 1900, 1950})
            self.assertEqual(reviewed["rent_price"] % 50, 0)
            self.assertEqual(reviewed["price_review_base_rent"], 1700)
            self.assertEqual(reviewed["price_review_adjustment"], reviewed["rent_price"] - 1700)
            seen.add(reviewed["rent_price"])
        self.assertGreaterEqual(len(seen), 2)

        seen_hundred = set()
        for _ in range(40):
            picked = pick_auto_price_review_floor_amount(100, 1800, 1950)
            self.assertIn(picked, {1800, 1900})
            seen_hundred.add(picked)
        self.assertGreaterEqual(len(seen_hundred), 1)

        custom_seen = set()
        for _ in range(80):
            reviewed = apply_auto_price_review(
                1900,
                {
                    "auto_price_review_enabled": "1",
                    "auto_price_review_mode": "subtract",
                    "auto_price_review_step": "50",
                    "auto_price_review_min": "50",
                    "auto_price_review_max": "200",
                    "auto_price_review_floor_min": "2000",
                    "auto_price_review_floor_max": "2200",
                },
            )
            self.assertIn(reviewed["rent_price"], {2000, 2050, 2100, 2150, 2200})
            custom_seen.add(reviewed["rent_price"])
        self.assertGreaterEqual(len(custom_seen), 2)

        kept = apply_auto_price_review(
            2400,
            {
                "auto_price_review_enabled": "1",
                "auto_price_review_mode": "subtract",
                "auto_price_review_step": "50",
                "auto_price_review_min": "50",
                "auto_price_review_max": "50",
                "auto_price_review_floor_min": "1800",
                "auto_price_review_floor_max": "1950",
            },
        )
        self.assertEqual(kept["rent_price"], 2350)

    def test_deposit_matches_final_rent_on_create_lookup_and_import(self):
        token = self.login()
        manual = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={
                "title": "Manual deposit match",
                "address": "11 Deposit St",
                "city": "Oakland",
                "rent_price": 2400,
                "deposit": 900,
                "status": "pending",
            },
        )
        self.assertEqual(manual.status_code, 201, manual.get_json())
        self.assertEqual(manual.get_json()["house"]["rent_price"], 2400)
        self.assertEqual(manual.get_json()["house"]["deposit"], 2400)
        edited = self.client.put(
            f"/api/admin/houses/{manual.get_json()['house']['id']}",
            headers=self.auth(token),
            json={"deposit": 1200},
        )
        self.assertEqual(edited.status_code, 200, edited.get_json())
        self.assertEqual(edited.get_json()["house"]["deposit"], 1200)
        self.assertEqual(edited.get_json()["house"]["rent_price"], 2400)

        report = self._report([
            self._report_property(
                1,
                "12 Import Deposit Ave, Sacramento, CA",
                "Sacramento",
                "95814",
                rent="$2,650",
                extras={"SECURITY_DEPOSIT_USD": "$1,000"},
            )
        ])
        imported = self.client.post(
            "/api/admin/import",
            headers=self.auth(token),
            json={"text": report, "status": "pending"},
        )
        self.assertEqual(imported.status_code, 201, imported.get_json())
        imported_house = imported.get_json()["created"][0]["house"]
        self.assertEqual(imported_house["rent_price"], 2650)
        self.assertEqual(imported_house["deposit"], 2650)

        lookup_report = self._report([
            self._report_property(
                1,
                "13 Lookup Deposit Ln, Sacramento, CA",
                "Sacramento",
                "95814",
                rent="$2,900",
                extras={"SECURITY_DEPOSIT_USD": "$500"},
            )
        ])

        def fake_urlopen(req, timeout=10):
            url = req.full_url if hasattr(req, "full_url") else req.get_full_url()
            if "generativelanguage.googleapis.com" in url:
                return FakeResponse(
                    {
                        "candidates": [
                            {
                                "finishReason": "STOP",
                                "content": {"parts": [{"text": lookup_report}]},
                            }
                        ]
                    }
                )
            raise OSError("blocked")

        with patch("app.urlopen", side_effect=fake_urlopen):
            lookup = self.client.post(
                "/api/admin/lookup",
                headers=self.auth(token),
                json={"address": "13 Lookup Deposit Ln, Sacramento, CA"},
            )
        self.assertEqual(lookup.status_code, 201, lookup.get_json())
        self.assertEqual(lookup.get_json()["house"]["rent_price"], 2900)
        self.assertEqual(lookup.get_json()["house"]["deposit"], 2900)

        self._enable_auto_price_review(token)
        with patch("price_review.random.choice", return_value=100):
            reviewed = self.client.post(
                "/api/admin/houses",
                headers=self.auth(token),
                json={
                    "title": "Reviewed deposit match",
                    "address": "14 Review Deposit St",
                    "city": "San Jose",
                    "rent_price": 2400,
                    "deposit": 100,
                    "status": "pending",
                },
            )
        self.assertEqual(reviewed.status_code, 201, reviewed.get_json())
        self.assertEqual(reviewed.get_json()["house"]["rent_price"], 2300)
        self.assertEqual(reviewed.get_json()["house"]["deposit"], 2300)

        with patch("price_review.random.choice", side_effect=[50, 1900]):
            floored = self.client.post(
                "/api/admin/houses",
                headers=self.auth(token),
                json={
                    "title": "Floored deposit match",
                    "address": "15 Floor Deposit St",
                    "city": "Fresno",
                    "rent_price": 1700,
                    "deposit": 200,
                    "status": "pending",
                },
            )
        self.assertEqual(floored.status_code, 201, floored.get_json())
        self.assertEqual(floored.get_json()["house"]["rent_price"], 1900)
        self.assertEqual(floored.get_json()["house"]["deposit"], 1900)
        self.assertEqual(floored.get_json()["house"]["price_review_base_rent"], 1700)

        rent_edit = self.client.put(
            f"/api/admin/houses/{manual.get_json()['house']['id']}",
            headers=self.auth(token),
            json={"rent_price": 2550},
        )
        self.assertEqual(rent_edit.status_code, 200, rent_edit.get_json())
        self.assertEqual(rent_edit.get_json()["house"]["rent_price"], 2550)
        self.assertEqual(rent_edit.get_json()["house"]["deposit"], 2550)

    def test_single_source_image_filter_prefers_amh_then_zillow_then_redfin_then_rent(self):
        amh_mixed = [
            "https://photos.zillowstatic.com/fp/aaa-p_e.jpg",
            "https://cdn.amh.com/fl14840/house/image-1-1976x1485.jpg",
            "https://ssl.cdn-redfin.com/photo/1.jpg",
            "https://cdn.amh.com/fl14840/house/image-2-3300x2475.jpeg",
            "https://www.amh.com/photos/cover.jpg",
        ]
        self.assertEqual(
            select_single_source_image_urls(amh_mixed),
            [
                "https://cdn.amh.com/fl14840/house/image-1-1976x1485.jpg",
                "https://cdn.amh.com/fl14840/house/image-2-3300x2475.jpeg",
                "https://www.amh.com/photos/cover.jpg",
            ],
        )
        mixed = [
            "https://ssl.cdn-redfin.com/photo/1.jpg",
            "https://photos.zillowstatic.com/fp/aaa-p_e.jpg",
            "https://ap.rdcpix.com/realtor1.jpg",
            "https://photos.zillowstatic.com/fp/bbb-p_e.jpg",
            "https://ssl.cdn-redfin.com/photo/2.jpg",
            "https://cdngeneral.rentcafe.com/dmg/photo1.jpg",
        ]
        self.assertEqual(
            select_single_source_image_urls(mixed),
            [
                "https://photos.zillowstatic.com/fp/aaa-p_e.jpg",
                "https://photos.zillowstatic.com/fp/bbb-p_e.jpg",
            ],
        )
        redfin_and_others = [
            "https://ap.rdcpix.com/realtor1.jpg",
            "https://ssl.cdn-redfin.com/photo/1.jpg",
            "https://images1.forrent.com/i2/photo1.jpg",
            "https://ap.rdcpix.com/realtor2.jpg",
            "https://ssl.cdn-redfin.com/photo/2.jpg",
            "https://ssl.cdn-redfin.com/photo/3.jpg",
        ]
        self.assertEqual(
            select_single_source_image_urls(redfin_and_others),
            [
                "https://ssl.cdn-redfin.com/photo/1.jpg",
                "https://ssl.cdn-redfin.com/photo/2.jpg",
                "https://ssl.cdn-redfin.com/photo/3.jpg",
            ],
        )
        rent_and_others = [
            "https://ap.rdcpix.com/realtor1.jpg",
            "https://www.rent.com/blog/photo.jpg",
            "https://ap.rdcpix.com/realtor2.jpg",
            "https://resource.rentcafe.com/image/upload/photo2.jpg",
            "https://images1.forrent.com/i2/photo3.jpg",
            "https://cdn.rentpath.com/photos/photo4.jpg",
        ]
        self.assertEqual(
            select_single_source_image_urls(rent_and_others),
            [
                "https://www.rent.com/blog/photo.jpg",
                "https://resource.rentcafe.com/image/upload/photo2.jpg",
                "https://images1.forrent.com/i2/photo3.jpg",
                "https://cdn.rentpath.com/photos/photo4.jpg",
            ],
        )
        largest = [
            "https://images.example.com/a.jpg",
            "https://cdn.othersite.com/1.jpg",
            "https://cdn.othersite.com/2.jpg",
            "https://cdn.othersite.com/3.jpg",
            "https://images.example.com/b.jpg",
        ]
        self.assertEqual(
            select_single_source_image_urls(largest),
            [
                "https://cdn.othersite.com/1.jpg",
                "https://cdn.othersite.com/2.jpg",
                "https://cdn.othersite.com/3.jpg",
            ],
        )

    def test_import_and_lookup_download_full_single_source_gallery_before_review(self):
        token = self.login()
        zillow_urls = [f"https://photos.zillowstatic.com/fp/house-{index}-p_e.jpg" for index in range(1, 13)]
        redfin_urls = [f"https://ssl.cdn-redfin.com/photo/{index}.jpg" for index in range(1, 4)]
        report = self._report([
            self._report_property(
                1,
                "77 Gallery St, Sacramento, CA",
                "Sacramento",
                "95814",
                extras={
                    "PRIMARY_IMAGE_URL": zillow_urls[0],
                    "ALL_IMAGE_URLS": " | ".join(zillow_urls + redfin_urls),
                },
            )
        ])
        seen = []

        def fake_ok(req, timeout=10):
            url = req.full_url if hasattr(req, "full_url") else req.get_full_url()
            headers = {key.lower(): value for key, value in req.headers.items()}
            self.assertIn("mozilla", (headers.get("user-agent") or "").lower())
            self.assertIn("image/", headers.get("accept") or "")
            if "zillowstatic.com" in url:
                self.assertEqual(headers.get("referer"), "https://www.zillow.com/")
                seen.append(url)
                return FakeResponse(TINY_PNG, content_type="image/png")
            raise OSError("blocked mixed-source image")

        with patch("app.urlopen", side_effect=fake_ok):
            imported = self.client.post(
                "/api/admin/import",
                headers=self.auth(token),
                json={"text": report, "status": "pending"},
            )
        self.assertEqual(imported.status_code, 201, imported.get_json())
        payload = imported.get_json()["created"][0]
        house = payload["house"]
        self.assertEqual(house["status"], "pending")
        self.assertEqual(house["photo_urls"], zillow_urls)
        self.assertEqual(payload["photos_downloaded"], 12)
        self.assertEqual(len(house["photos"]), 12)
        self.assertFalse(payload["no_images_found"])
        self.assertEqual(sorted(seen), sorted(zillow_urls))
        pending = self.client.get("/api/admin/houses?status=pending&full=1", headers=self.auth(token)).get_json()["houses"]
        queued = next(item for item in pending if item["id"] == house["id"])
        self.assertEqual(len(queued["photos"]), 12)

        lookup_report = self._report([
            self._report_property(
                1,
                "78 Lookup Gallery St, Sacramento, CA",
                "Sacramento",
                "95814",
                extras={
                    "PRIMARY_IMAGE_URL": redfin_urls[0],
                    "ALL_IMAGE_URLS": " | ".join(redfin_urls),
                },
            )
        ])
        lookup_seen = []

        def fake_lookup(req, timeout=10):
            url = req.full_url if hasattr(req, "full_url") else req.get_full_url()
            if "generativelanguage.googleapis.com" in url:
                return FakeResponse(
                    {
                        "candidates": [
                            {
                                "finishReason": "STOP",
                                "content": {"parts": [{"text": lookup_report}]},
                            }
                        ]
                    }
                )
            headers = {key.lower(): value for key, value in req.headers.items()}
            self.assertEqual(headers.get("referer"), "https://www.redfin.com/")
            lookup_seen.append(url)
            return FakeResponse(TINY_PNG, content_type="image/png")

        with patch("app.urlopen", side_effect=fake_lookup):
            lookup = self.client.post(
                "/api/admin/lookup",
                headers=self.auth(token),
                json={"address": "78 Lookup Gallery St, Sacramento, CA"},
            )
        self.assertEqual(lookup.status_code, 201, lookup.get_json())
        lookup_house = lookup.get_json()["house"]
        self.assertEqual(lookup_house["status"], "pending")
        self.assertEqual(lookup_house["photo_urls"], redfin_urls)
        self.assertEqual(lookup.get_json()["photos_downloaded"], 3)
        self.assertEqual(len(lookup_house["photos"]), 3)
        self.assertEqual(sorted(lookup_seen), sorted(redfin_urls))

        rent_urls = [
            "https://cdngeneral.rentcafe.com/dmg/house-a.jpg",
            "https://images1.forrent.com/i2/house-b.jpg",
        ]
        rent_report = self._report([
            self._report_property(
                1,
                "79 Rent Gallery St, Sacramento, CA",
                "Sacramento",
                "95814",
                extras={
                    "PRIMARY_IMAGE_URL": rent_urls[0],
                    "ALL_IMAGE_URLS": " | ".join(rent_urls + ["https://ap.rdcpix.com/realtor-extra.jpg"]),
                },
            )
        ])
        rent_seen = []

        def fake_rent(req, timeout=10):
            url = req.full_url if hasattr(req, "full_url") else req.get_full_url()
            headers = {key.lower(): value for key, value in req.headers.items()}
            self.assertEqual(headers.get("referer"), "https://www.rent.com/")
            rent_seen.append(url)
            return FakeResponse(TINY_PNG, content_type="image/png")

        with patch("app.urlopen", side_effect=fake_rent):
            rent_imported = self.client.post(
                "/api/admin/import",
                headers=self.auth(token),
                json={"text": rent_report, "status": "pending"},
            )
        self.assertEqual(rent_imported.status_code, 201, rent_imported.get_json())
        rent_house = rent_imported.get_json()["created"][0]["house"]
        self.assertEqual(rent_house["photo_urls"], rent_urls)
        self.assertEqual(rent_imported.get_json()["created"][0]["photos_downloaded"], 2)
        self.assertEqual(sorted(rent_seen), sorted(rent_urls))

    def test_blank_lease_term_defaults_to_one_year(self):
        token = self.login()
        created = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={"title": "Lease default", "address": "1 Lease St", "city": "Napa", "rent_price": 2100, "lease_term": "", "status": "pending"},
        )
        self.assertEqual(created.status_code, 201, created.get_json())
        self.assertEqual(created.get_json()["house"]["lease_term"], "1 year")

        report = self._report([
            self._report_property(
                1,
                "2 Lease Ave, Sacramento, CA",
                "Sacramento",
                "95814",
                extras={"LEASE_DURATION_OPTIONS": "N/A"},
            )
        ])
        imported = self.client.post(
            "/api/admin/import",
            headers=self.auth(token),
            json={"text": report, "status": "pending"},
        )
        self.assertEqual(imported.status_code, 201, imported.get_json())
        self.assertEqual(imported.get_json()["created"][0]["house"]["lease_term"], "1 year")

        kept = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={"title": "Custom lease", "address": "3 Lease St", "city": "Napa", "rent_price": 2100, "lease_term": "Month-to-month", "status": "pending"},
        )
        self.assertEqual(kept.status_code, 201, kept.get_json())
        self.assertEqual(kept.get_json()["house"]["lease_term"], "Month-to-month")

    def test_backend_sitemap_lists_published_share_urls_only(self):
        token = self.login()
        pending = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={"title": "Pending home", "address": "1 Pending St", "city": "Fresno", "rent_price": 1800, "status": "pending"},
        )
        pending_id = pending.get_json()["house"]["id"]
        delisted = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={"title": "Unlisted home", "address": "2 Quiet St", "city": "Fresno", "rent_price": 1900, "status": "delisted"},
        )
        delisted_id = delisted.get_json()["house"]["id"]
        public_id = self._publish_house(title="Published home", address="3 Live St", city="Fresno", rent_price=2100)
        response = self.client.get("/sitemap.xml")
        self.assertEqual(response.status_code, 200)
        self.assertIn("xml", response.content_type)
        xml_text = response.get_data(as_text=True)
        root = ET.fromstring(xml_text)
        self.assertTrue(root.tag.endswith("urlset"))
        locs = [node.text for node in root.findall(".//{http://www.sitemaps.org/schemas/sitemap/0.9}loc")]
        if not locs:
            locs = [node.text for node in root.findall(".//loc")]
        self.assertIn("https://openporch.homes/", locs)
        self.assertTrue(any(loc.endswith("/share/" + public_id) for loc in locs))
        self.assertFalse(any(pending_id in (loc or "") for loc in locs))
        self.assertFalse(any(delisted_id in (loc or "") for loc in locs))
        lastmods = [node.text for node in root.findall(".//{http://www.sitemaps.org/schemas/sitemap/0.9}lastmod")]
        if not lastmods:
            lastmods = [node.text for node in root.findall(".//lastmod")]
        self.assertTrue(lastmods)
        self.assertTrue(all(value and len(value) >= 10 for value in lastmods))

    def test_backend_robots_and_llms_discovery_files(self):
        public_id = self._publish_house(title="Discovery home", address="9 Oak St", city="Sacramento", rent_price=2400)
        robots = self.client.get("/robots.txt")
        self.assertEqual(robots.status_code, 200)
        robots_text = robots.get_data(as_text=True)
        self.assertIn("Allow: /share/", robots_text)
        self.assertIn("Allow: /sitemap.xml", robots_text)
        self.assertIn("Allow: /llms.txt", robots_text)
        self.assertIn("Disallow: /api/admin/", robots_text)
        self.assertIn("User-agent: Googlebot", robots_text)
        self.assertIn("User-agent: OAI-SearchBot", robots_text)
        self.assertIn("Sitemap:", robots_text)
        llms = self.client.get("/llms.txt")
        self.assertEqual(llms.status_code, 200)
        self.assertIn("text/markdown", llms.content_type)
        llms_text = llms.get_data(as_text=True)
        self.assertIn("Openporch Homes", llms_text)
        self.assertIn("Owner's Listed Rent Price", llms_text)
        self.assertIn("California", llms_text)
        self.assertIn("Florida", llms_text)
        self.assertIn("/share/" + public_id, llms_text)
        self.assertIn("hello@openporchhomes.com", llms_text)

    def test_share_page_includes_json_ld_and_open_graph(self):
        token = self.login()
        created = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={
                "title": "Schema House",
                "address": "40 Pine St",
                "city": "San Diego",
                "state": "CA",
                "zip_code": "92101",
                "rent_price": 3600,
                "beds": 2,
                "baths": 2,
                "sqft": 1100,
                "property_type": "House",
                "status": "delisted",
            },
        )
        house_id = created.get_json()["house"]["id"]
        self.client.post(
            f"/api/admin/houses/{house_id}/status",
            headers=self.auth(token),
            json={"status": "public"},
        )
        page = self.client.get("/share/" + house_id)
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn('property="og:title"', html)
        self.assertIn('property="og:description"', html)
        self.assertIn('property="og:url"', html)
        self.assertIn('property="og:type"', html)
        self.assertIn('name="twitter:card"', html)
        self.assertIn('name="twitter:title"', html)
        self.assertIn('name="twitter:description"', html)
        self.assertIn('rel="canonical"', html)
        self.assertNotIn(".html", html.split('rel="canonical"', 1)[1][:180])
        match = re.search(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
        self.assertIsNotNone(match)
        data = json.loads(match.group(1))
        self.assertEqual(data["@type"], "SingleFamilyResidence")
        self.assertEqual(data["address"]["addressRegion"], "CA")
        self.assertEqual(data["address"]["addressLocality"], "San Diego")
        self.assertEqual(data["offers"]["priceCurrency"], "USD")
        self.assertEqual(data["offers"]["price"], 3600)
        self.assertEqual(data["numberOfBedrooms"], 2)
        self.assertEqual(data["numberOfBathroomsTotal"], 2)

    def test_static_seo_files_and_homepage_json_ld(self):
        root = Path(__file__).resolve().parent.parent
        robots = (root / "robots.txt").read_text(encoding="utf-8")
        self.assertIn("User-agent: *", robots)
        self.assertIn("User-agent: Googlebot", robots)
        self.assertIn("User-agent: Bingbot", robots)
        self.assertIn("User-agent: GPTBot", robots)
        self.assertIn("User-agent: PerplexityBot", robots)
        self.assertIn("User-agent: ClaudeBot", robots)
        self.assertIn("Allow: /", robots)
        self.assertIn("Disallow: /admin/", robots)
        self.assertIn("Disallow: /admin.html", robots)
        self.assertIn("Sitemap: https://openporch.homes/sitemap.xml", robots)

        sitemap = ET.parse(root / "sitemap.xml").getroot()
        self.assertTrue(sitemap.tag.endswith("urlset"))
        sitemap_text = (root / "sitemap.xml").read_text(encoding="utf-8")
        self.assertIn("https://openporch.homes/", sitemap_text)
        self.assertIn("<changefreq>daily</changefreq>", sitemap_text)
        self.assertIn("<priority>1.0</priority>", sitemap_text)
        self.assertIn("<lastmod>", sitemap_text)

        llms = (root / "llms.txt").read_text(encoding="utf-8")
        llms_full = (root / "llms-full.txt").read_text(encoding="utf-8")
        self.assertTrue(llms.startswith("# Openporch Homes"))
        self.assertIn("Owner's Listed Rent Price", llms)
        self.assertIn("Compare Rent", llms)
        self.assertTrue(llms_full.startswith("# Openporch Homes"))
        self.assertIn("California", llms_full)
        self.assertIn("Florida", llms_full)
        self.assertIn("Florida", (root / "llms.txt").read_text(encoding="utf-8"))
        self.assertIn("Florida", json.loads((root / "site.webmanifest").read_text(encoding="utf-8"))["description"])

        manifest = json.loads((root / "site.webmanifest").read_text(encoding="utf-8"))
        self.assertEqual(manifest["name"], "Openporch Homes")
        self.assertEqual(manifest["short_name"], "Openporch")
        self.assertTrue(manifest["description"])
        self.assertEqual(manifest["theme_color"], "#9E3F2C")
        self.assertEqual(manifest["background_color"], "#F6EFE4")
        icon_srcs = {icon["src"] for icon in manifest["icons"]}
        self.assertIn("favicon-192.png", icon_srcs)
        self.assertIn("apple-touch-icon.png", icon_srcs)

        index_html = (root / "index.html").read_text(encoding="utf-8")
        self.assertIn("Florida and California", index_html)
        self.assertIn("Search Florida or California city, ZIP, or address...", index_html)
        self.assertIn('rel="canonical" href="https://openporch.homes/"', index_html)
        self.assertIn('rel="manifest" href="./site.webmanifest"', index_html)
        blocks = re.findall(r'<script type="application/ld\+json">(.*?)</script>', index_html, re.S)
        self.assertTrue(blocks)
        parsed = [json.loads(block) for block in blocks]
        graph = parsed[0].get("@graph") or parsed
        types = []
        faq = None
        for item in graph:
            item_type = item.get("@type")
            if isinstance(item_type, list):
                types.extend(item_type)
            else:
                types.append(item_type)
            if item_type == "FAQPage" or (isinstance(item_type, list) and "FAQPage" in item_type):
                faq = item
        self.assertIn("RealEstateAgent", types)
        self.assertIn("Organization", types)
        self.assertIn("WebSite", types)
        self.assertIn("FAQPage", types)
        self.assertIsNotNone(faq)
        for question in faq["mainEntity"]:
            name = question["name"]
            answer = question["acceptedAnswer"]["text"]
            self.assertIn("<summary>" + name + "</summary>", index_html)
            self.assertIn("<p>" + answer + "</p>", index_html)

        admin_index = (root / "admin" / "index.html").read_text(encoding="utf-8")
        admin_html = (root / "admin.html").read_text(encoding="utf-8")
        self.assertIn('content="noindex, nofollow"', admin_index)
        self.assertIn('content="noindex, nofollow"', admin_html)

    def _push_config(self, token):
        res = self.client.get("/api/admin/push-config", headers=self.auth(token))
        self.assertEqual(res.status_code, 200, res.get_json())
        return res.get_json()

    def test_push_token_generation_rotation_and_toggle(self):
        token = self.login()
        first = self._push_config(token)
        self.assertTrue(first["enabled"])
        self.assertTrue(first["token"])
        self.assertGreaterEqual(len(first["token"]), 24)
        self.assertTrue(first["endpoint_url"].endswith("/api/ingest/" + first["token"]))
        self.assertTrue(first["admin_push_base_url"].endswith("/admin/"))
        self.assertNotIn(".html", first["admin_push_base_url"])
        again = self._push_config(token)
        self.assertEqual(again["token"], first["token"])

        rotated = self.client.post(
            "/api/admin/push-config",
            headers=self.auth(token),
            json={"rotate": True},
        )
        self.assertEqual(rotated.status_code, 200, rotated.get_json())
        new_token = rotated.get_json()["token"]
        self.assertNotEqual(new_token, first["token"])
        report = self._report([
            self._report_property(1, "11 Push St, Sacramento, CA", "Sacramento", "95814"),
        ])
        old = self.client.post("/api/ingest/" + first["token"], data=report, content_type="text/plain")
        self.assertEqual(old.status_code, 404)
        fresh = self.client.post("/api/ingest/" + new_token, data=report, content_type="text/plain")
        self.assertEqual(fresh.status_code, 201, fresh.get_json())

        disabled = self.client.post(
            "/api/admin/push-config",
            headers=self.auth(token),
            json={"enabled": False},
        )
        self.assertEqual(disabled.status_code, 200)
        self.assertFalse(disabled.get_json()["enabled"])
        blocked = self.client.post("/api/ingest/" + new_token, data=report, content_type="text/plain")
        self.assertEqual(blocked.status_code, 403)
        enabled = self.client.post(
            "/api/admin/push-config",
            headers=self.auth(token),
            json={"enabled": True},
        )
        self.assertTrue(enabled.get_json()["enabled"])

    def test_ingest_plain_and_json_creates_pending_only(self):
        admin = self.login()
        push = self._push_config(admin)
        report = self._report([
            self._report_property(1, "12 Ingest Ave, Oakland, CA", "Oakland", "94611", rent="$2,900"),
        ])
        plain = self.client.post(
            "/api/ingest/" + push["token"],
            data=report,
            content_type="text/plain",
        )
        self.assertEqual(plain.status_code, 201, plain.get_json())
        body = plain.get_json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["status"], "pending")
        self.assertEqual(body["houses_detected"], 1)
        self.assertIn("awaiting admin approval", body["message"])

        json_push = self.client.post(
            "/api/ingest",
            headers={"X-OpenPorch-Push-Token": push["token"], "Content-Type": "application/json"},
            json={"report_text": report, "source_label": "Grok", "source_url": "https://example.com/report"},
        )
        self.assertEqual(json_push.status_code, 201, json_push.get_json())
        bearer = self.client.post(
            "/api/ingest",
            headers={"Authorization": "Bearer " + push["token"], "Content-Type": "application/json"},
            json={"text": report, "source_label": "ChatGPT"},
        )
        self.assertEqual(bearer.status_code, 201, bearer.get_json())
        houses_alias = self.client.post(
            "/api/ingest/" + push["token"],
            json={"houses": [{"title": "JSON Push", "address": "88 JSON St", "city": "Napa", "rent_price": 2400}]},
        )
        self.assertEqual(houses_alias.status_code, 201, houses_alias.get_json())

        bad = self.client.post("/api/ingest/not-the-token", data=report, content_type="text/plain")
        self.assertEqual(bad.status_code, 404)
        empty = self.client.post("/api/ingest/" + push["token"], data="", content_type="text/plain")
        self.assertEqual(empty.status_code, 400)
        self.assertIn("Florida or California rental", empty.get_json().get("hint") or empty.get_json().get("error"))
        garbage = self.client.post(
            "/api/ingest/" + push["token"],
            data="this is not a report",
            content_type="text/plain",
        )
        self.assertEqual(garbage.status_code, 400)

        pending_houses = self.client.get("/api/admin/houses?status=pending", headers=self.auth(admin)).get_json()["houses"]
        self.assertEqual(pending_houses, [])
        listed = self.client.get("/api/admin/push-requests?status=pending", headers=self.auth(admin)).get_json()
        self.assertEqual(listed["pending_count"], 4)
        self.assertEqual(listed["requests"][0]["status"], "pending")

    def test_accept_push_request_imports_review_list_pipeline(self):
        admin = self.login()
        self._enable_auto_price_review(admin)
        push = self._push_config(admin)
        report = self._report([
            self._report_property(
                1,
                "40 Review Push, Sacramento, CA",
                "Sacramento",
                "95814",
                rent="$3,600",
                extras={"LEASE_DURATION_OPTIONS": "N/A", "OTHER_SITE_RENT_PRICES": "Zillow: $3,600/mo"},
            ),
        ])
        queued = self.client.post("/api/ingest/" + push["token"], data=report, content_type="text/plain")
        request_id = queued.get_json()["request_id"]
        with patch("price_review.random.choice", return_value=100):
            accepted = self.client.post(
                f"/api/admin/push-requests/{request_id}/accept",
                headers=self.auth(admin),
                json={},
            )
        self.assertEqual(accepted.status_code, 200, accepted.get_json())
        payload = accepted.get_json()
        self.assertEqual(payload["status"], "accepted")
        house = payload["created"][0]["house"]
        self.assertEqual(house["status"], "pending")
        self.assertEqual(house["price_review_base_rent"], 3600)
        self.assertEqual(house["rent_price"], 3500)
        self.assertEqual(house["deposit"], 3500)
        self.assertEqual(house["lease_term"], "1 year")
        listed = self.client.get("/api/admin/push-requests?status=accepted", headers=self.auth(admin)).get_json()
        self.assertEqual(listed["requests"][0]["id"], request_id)
        self.assertEqual(listed["requests"][0]["imported_house_ids"], [house["id"]])

        floor_report = self._report([
            self._report_property(1, "41 Floor Push, Fresno, CA", "Fresno", "93721", rent="$1,200"),
        ])
        floor_queued = self.client.post("/api/ingest/" + push["token"], data=floor_report, content_type="text/plain")
        with patch("price_review.random.choice", side_effect=[50, 1850]):
            floor_accepted = self.client.post(
                f"/api/admin/push-requests/{floor_queued.get_json()['request_id']}/accept",
                headers=self.auth(admin),
                json={"skip_duplicates": True},
            )
        self.assertEqual(floor_accepted.status_code, 200, floor_accepted.get_json())
        floor_house = floor_accepted.get_json()["created"][0]["house"]
        self.assertEqual(floor_house["rent_price"], 1850)
        self.assertEqual(floor_house["deposit"], 1850)

        dup_queued = self.client.post("/api/ingest/" + push["token"], data=report, content_type="text/plain")
        pending = self.client.get("/api/admin/push-requests?status=pending", headers=self.auth(admin)).get_json()
        preview = pending["requests"][0]["houses"][0]
        self.assertTrue(preview["is_duplicate"])
        skipped = self.client.post(
            f"/api/admin/push-requests/{dup_queued.get_json()['request_id']}/accept",
            headers=self.auth(admin),
            json={"skip_duplicates": True},
        )
        self.assertEqual(skipped.status_code, 200, skipped.get_json())
        self.assertEqual(skipped.get_json()["count"], 0)
        self.assertTrue(skipped.get_json()["skipped_duplicates"])

    def test_reject_push_request_creates_no_houses(self):
        admin = self.login()
        push = self._push_config(admin)
        report = self._report([
            self._report_property(1, "50 Reject Rd, San Jose, CA", "San Jose", "95112"),
        ])
        queued = self.client.post("/api/ingest/" + push["token"], data=report, content_type="text/plain")
        request_id = queued.get_json()["request_id"]
        rejected = self.client.post(
            f"/api/admin/push-requests/{request_id}/reject",
            headers=self.auth(admin),
            json={"note": "Not a match"},
        )
        self.assertEqual(rejected.status_code, 200, rejected.get_json())
        self.assertEqual(rejected.get_json()["status"], "rejected")
        self.assertEqual(rejected.get_json()["request"]["note"], "Not a match")
        houses = self.client.get("/api/admin/houses?status=pending", headers=self.auth(admin)).get_json()["houses"]
        self.assertEqual(houses, [])
        deleted = self.client.delete(f"/api/admin/push-requests/{request_id}", headers=self.auth(admin))
        self.assertEqual(deleted.status_code, 200)

    def test_fetch_url_ssrf_and_pastebin_normalization(self):
        admin = self.login()
        blocked = self.client.post(
            "/api/admin/push-requests/fetch-url",
            headers=self.auth(admin),
            json={"url": "http://127.0.0.1/secret"},
        )
        self.assertEqual(blocked.status_code, 400)
        private = self.client.post(
            "/api/admin/push-requests/fetch-url",
            headers=self.auth(admin),
            json={"url": "http://192.168.1.20/report.txt"},
        )
        self.assertEqual(private.status_code, 400)
        metadata = self.client.post(
            "/api/admin/push-requests/fetch-url",
            headers=self.auth(admin),
            json={"url": "http://169.254.169.254/latest/meta-data"},
        )
        self.assertEqual(metadata.status_code, 400)

        report = self._report([
            self._report_property(1, "60 Pastebin Way, Berkeley, CA", "Berkeley", "94704"),
        ])
        seen = {}

        def fake_urlopen(req, timeout=10):
            url = req.full_url if hasattr(req, "full_url") else req.get_full_url()
            seen["url"] = url
            seen["timeout"] = timeout
            return FakeResponse(report, content_type="text/plain")

        def fake_getaddrinfo(host, *args, **kwargs):
            return [(None, None, None, None, ("1.1.1.1", 0))]

        with patch("app.urlopen", side_effect=fake_urlopen), patch("push_ingest.socket.getaddrinfo", side_effect=fake_getaddrinfo):
            fetched = self.client.post(
                "/api/admin/push-requests/fetch-url",
                headers=self.auth(admin),
                json={"url": "https://pastebin.com/AbCdEf12"},
            )
        self.assertEqual(fetched.status_code, 201, fetched.get_json())
        self.assertEqual(seen["url"], "https://pastebin.com/raw/AbCdEf12")
        self.assertEqual(fetched.get_json()["status"], "pending")
        self.assertEqual(fetched.get_json()["houses_detected"], 1)
        houses = self.client.get("/api/admin/houses?status=pending", headers=self.auth(admin)).get_json()["houses"]
        self.assertEqual(houses, [])

    def test_from_link_push_request_stays_pending(self):
        admin = self.login()
        report = self._report([
            self._report_property(1, "70 Link Ln, Napa, CA", "Napa", "94559"),
        ])
        encoded = json.dumps({"report_text": report, "source_label": "Claude"})
        import base64
        payload = base64.urlsafe_b64encode(encoded.encode("utf-8")).decode("ascii").rstrip("=")
        created = self.client.post(
            "/api/admin/push-requests/from-link",
            headers=self.auth(admin),
            json={"push": payload},
        )
        self.assertEqual(created.status_code, 201, created.get_json())
        self.assertEqual(created.get_json()["status"], "pending")
        self.assertEqual(created.get_json()["request"]["source_type"], "prompt_link")
        self.assertEqual(created.get_json()["request"]["source_label"], "Claude")
        houses = self.client.get("/api/admin/houses?status=pending", headers=self.auth(admin)).get_json()["houses"]
        self.assertEqual(houses, [])
        pending = self.client.get("/api/admin/push-requests?status=pending", headers=self.auth(admin)).get_json()
        self.assertEqual(pending["pending_count"], 1)

    def test_florida_and_california_addresses_parse_store_and_filter(self):
        token = self.login()
        florida = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={
                "title": "Brickell rental",
                "address": "1200 Brickell Ave, Miami, FL 33131",
                "city": "Miami",
                "state": "CA",
                "zip_code": "33131",
                "rent_price": 3200,
                "beds": 2,
                "baths": 2,
                "status": "delisted",
            },
        )
        self.assertEqual(florida.status_code, 201, florida.get_json())
        florida_house = florida.get_json()["house"]
        self.assertEqual(florida_house["state"], "FL")
        self.assertEqual(florida_house["area"], "miami")
        california = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={
                "title": "Oakland rental",
                "address": "123 Main St, Oakland, CA 94612",
                "city": "Oakland",
                "zip_code": "94612",
                "rent_price": 2800,
                "beds": 2,
                "baths": 1,
                "status": "delisted",
            },
        )
        self.assertEqual(california.status_code, 201, california.get_json())
        california_house = california.get_json()["house"]
        self.assertEqual(california_house["state"], "CA")
        self.assertEqual(california_house["area"], "bay-area")
        for house_id in (florida_house["id"], california_house["id"]):
            listed = self.client.post(
                f"/api/admin/houses/{house_id}/status",
                headers=self.auth(token),
                json={"status": "public"},
            )
            self.assertEqual(listed.status_code, 200)

        florida_only = self.client.get("/api/houses?state=FL").get_json()
        self.assertEqual(florida_only["count"], 1)
        self.assertEqual(florida_only["houses"][0]["state"], "FL")
        california_only = self.client.get("/api/houses?state=California").get_json()
        self.assertEqual(california_only["count"], 1)
        self.assertEqual(california_only["houses"][0]["state"], "CA")
        miami = self.client.get("/api/houses?area=miami").get_json()
        self.assertEqual(miami["count"], 1)
        self.assertEqual(miami["houses"][0]["city"], "Miami")
        zip_search = self.client.get("/api/houses?q=33131").get_json()
        self.assertEqual(zip_search["count"], 1)
        city_search = self.client.get("/api/houses?q=Miami").get_json()
        self.assertEqual(city_search["count"], 1)
        florida_name = self.client.get("/api/houses?q=Florida").get_json()
        self.assertEqual(florida_name["count"], 1)

        report = self._report([
            self._report_property(
                1,
                "88 Ocean Dr, Miami Beach, FL",
                "Miami Beach",
                "33139",
                rent="$4,100",
                extras={"COUNTY": "Miami-Dade"},
                state="FL",
            ),
        ]).replace("STATE: California", "STATE: Florida")
        imported = self.client.post(
            "/api/admin/import",
            headers=self.auth(token),
            json={"text": report, "status": "pending"},
        )
        self.assertEqual(imported.status_code, 201, imported.get_json())
        imported_house = imported.get_json()["created"][0]["house"]
        self.assertEqual(imported_house["state"], "FL")
        self.assertEqual(imported_house["city"], "Miami Beach")
        self.assertEqual(imported_house["area"], "miami")

        llms = self.client.get("/llms.txt").get_data(as_text=True)
        self.assertIn("Florida", llms)
        self.assertIn("California", llms)
        share = self.client.get("/share/" + florida_house["id"])
        self.assertEqual(share.status_code, 200)
        share_html = share.get_data(as_text=True)
        self.assertIn("Miami", share_html)
        match = re.search(r'<script type="application/ld\+json">(.*?)</script>', share_html, re.S)
        self.assertIsNotNone(match)
        data = json.loads(match.group(1))
        self.assertEqual(data["address"]["addressRegion"], "FL")
        self.assertEqual(data["address"]["addressLocality"], "Miami")

    def test_amh_report_parses_3d_tour_aliases_and_hides_source(self):
        token = self.login()
        tour = "https://www.insidemaps.com/app/walkthrough-tour/?p=3OZjD2WrU8"
        report = self._report([
            self._report_property(
                1,
                "10023 Reagan Dairy Trail, Bradenton, FL",
                "Bradenton",
                "34212",
                rent="$2,895",
                state="FL",
                extras={
                    "COUNTY": "Manatee",
                    "PRIMARY_LISTING_URL": "https://www.amh.com/p/fl/bradenton/10023-reagan-dairy-trail-bradenton-fl-34212--fl14840",
                    "SOURCES_USED": "amh.com | Zillow | Redfin",
                    "OTHER_SITE_RENT_PRICES": (
                        "AMH Homes: $2,895/mo :: https://www.amh.com/p/fl/bradenton/10023-reagan-dairy-trail-bradenton-fl-34212--fl14840 | "
                        "Zillow: $2,950/mo | Redfin: $2,975/mo | Rent.com: $2,940/mo | "
                        "American Homes 4 Rent: $2,895/mo"
                    ),
                    "PRIMARY_IMAGE_URL": "https://cdn.amh.com/fl14840/house/image-1-1976x1485.jpg",
                    "ALL_IMAGE_URLS": "https://cdn.amh.com/fl14840/house/image-1-1976x1485.jpg | https://photos.zillowstatic.com/fp/skip-p_e.jpg",
                    "VIRTUAL_TOUR_3D_URLS": "NONE",
                    "LISTING_DESCRIPTION_CLEAN": "AMH Homes 4 bed in Bradenton with a fenced yard. Listed by American Homes 4 Rent.",
                    "NEIGHBORHOOD_NAME": "Greenfield Plantation",
                },
            )
        ]).replace("STATE: California", "STATE: Florida").replace(
            "VIRTUAL_TOUR_3D_URLS: NONE",
            "VIRTUAL_TOUR_3D_URLS: NONE\n3D Tour Link: " + tour,
        )
        parsed = parse_rental_report(report)
        mapped = parsed["houses"][0]
        self.assertEqual(mapped["virtual_tour_url"], tour)
        self.assertEqual(mapped["virtual_tour_enabled"], 1)
        self.assertEqual([item["source"] for item in mapped["rent_comparisons"]], ["Zillow", "Redfin", "Rent.com"])
        self.assertNotIn("AMH", mapped["description"])
        self.assertNotIn("American Homes 4 Rent", mapped["description"])
        self.assertEqual(
            mapped["photo_urls"],
            ["https://cdn.amh.com/fl14840/house/image-1-1976x1485.jpg"],
        )

        def fake_image(req, timeout=10):
            return FakeResponse(TINY_PNG, content_type="image/png")

        with patch("app.urlopen", side_effect=fake_image):
            imported = self.client.post(
                "/api/admin/import",
                headers=self.auth(token),
                json={"text": report, "status": "pending"},
            )
        self.assertEqual(imported.status_code, 201, imported.get_json())
        house = imported.get_json()["created"][0]["house"]
        self.assertEqual(house["virtual_tour_url"], tour)
        self.assertTrue(house["has_virtual_tour"])
        self.assertEqual([item["source"] for item in house["rent_comparisons"]], ["Zillow", "Redfin", "Rent.com"])
        self.assertNotIn("amh", (house["description"] or "").lower())
        self.assertNotIn("american homes 4 rent", (house["description"] or "").lower())
        house_id = house["id"]
        published = self._publish_admin_house(token, house_id)
        self.assertEqual(published["status"], "public")
        public_house = self.client.get(f"/api/houses/{house_id}").get_json()["house"]
        public_blob = json.dumps(public_house).lower()
        self.assertEqual(public_house["virtual_tour_url"], tour)
        self.assertTrue(public_house["has_virtual_tour"])
        self.assertEqual([item["source"] for item in public_house["rent_comparisons"]], ["Zillow", "Redfin", "Rent.com"])
        self.assertNotIn("amh", public_blob)
        self.assertNotIn("american homes 4 rent", public_blob)
        self.assertEqual(public_house["zillow_url"], "")

        push = self._push_config(token)
        push_report = report.replace("10023 Reagan Dairy Trail", "10024 Reagan Dairy Trail")
        queued = self.client.post("/api/ingest/" + push["token"], data=push_report, content_type="text/plain")
        self.assertEqual(queued.status_code, 201, queued.get_json())
        with patch("app.urlopen", side_effect=fake_image):
            accepted = self.client.post(
                f"/api/admin/push-requests/{queued.get_json()['request_id']}/accept",
                headers=self.auth(token),
                json={},
            )
        self.assertEqual(accepted.status_code, 200, accepted.get_json())
        pushed = accepted.get_json()["created"][0]["house"]
        self.assertEqual(pushed["virtual_tour_url"], tour)
        self.assertEqual([item["source"] for item in pushed["rent_comparisons"]], ["Zillow", "Redfin", "Rent.com"])

        lookup_report = report.replace("10023 Reagan Dairy Trail", "10025 Reagan Dairy Trail")

        def fake_lookup(req, timeout=10):
            url = req.full_url if hasattr(req, "full_url") else req.get_full_url()
            if "generativelanguage.googleapis.com" in url:
                prompt = json.loads(req.data.decode("utf-8"))["contents"][0]["parts"][0]["text"]
                self.assertIn("amh.com", prompt.lower())
                self.assertIn("3D Tour Link", prompt)
                return FakeResponse(
                    {
                        "candidates": [
                            {
                                "finishReason": "STOP",
                                "content": {"parts": [{"text": lookup_report}]},
                            }
                        ]
                    }
                )
            return FakeResponse(TINY_PNG, content_type="image/png")

        with patch("app.urlopen", side_effect=fake_lookup):
            lookup = self.client.post(
                "/api/admin/lookup",
                headers=self.auth(token),
                json={"address": "10025 Reagan Dairy Trail, Bradenton, FL"},
            )
        self.assertEqual(lookup.status_code, 201, lookup.get_json())
        lookup_house = lookup.get_json()["house"]
        self.assertEqual(lookup_house["virtual_tour_url"], tour)
        self.assertEqual([item["source"] for item in lookup_house["rent_comparisons"]], ["Zillow", "Redfin", "Rent.com"])

    def test_amh_comparisons_are_excluded_and_other_sites_still_work(self):
        self.assertEqual(
            parse_rent_comparisons(
                "AMH: $2,895/mo | Zillow: $2,950/mo | American Homes 4 Rent: $2,900/mo | Apartments.com: $2,940/mo"
            ),
            [
                {"source": "Zillow", "price": 2950},
                {"source": "Apartments.com", "price": 2940},
            ],
        )
        self.assertEqual(
            parse_rent_comparisons(
                [
                    {"source": "amh.com", "price": 2895, "url": "https://www.amh.com/p/example"},
                    {"source": "Realtor.com", "price": 2990, "url": "https://www.realtor.com/example"},
                    {"source": "Trulia", "price": 2975},
                    {"source": "Zillow", "price": 2950, "official_rent_source": "AMH Homes"},
                ]
            ),
            [
                {"source": "Realtor.com", "price": 2990, "url": "https://www.realtor.com/example"},
                {"source": "Trulia", "price": 2975},
            ],
        )
        self.assertEqual(sanitize_renter_facing_text("Bright AMH Homes rental from American Homes 4 Rent."), "Bright rental.")
        self.assertEqual(
            sanitize_renter_facing_text("4 bed home with a fenced yard. Listed by American Homes 4 Rent."),
            "4 bed home with a fenced yard.",
        )
        token = self.login()
        created = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={
                "title": "AMH Homes Bradenton rental",
                "address": "12 Compare St",
                "city": "Bradenton",
                "state": "FL",
                "rent_price": 2800,
                "description": "Managed by American Homes 4 Rent on amh.com.",
                "rent_comparisons": [
                    {"source": "AMH Homes", "price": 2895, "url": "https://www.amh.com/example"},
                    {"source": "Zillow", "price": 2950, "url": "https://www.zillow.com/example"},
                    {"source": "Redfin", "price": 2975},
                ],
                "status": "pending",
            },
        )
        self.assertEqual(created.status_code, 201, created.get_json())
        house = created.get_json()["house"]
        self.assertEqual([item["source"] for item in house["rent_comparisons"]], ["Zillow", "Redfin"])
        self.assertNotIn("amh", (house["title"] or "").lower())
        self.assertNotIn("american homes 4 rent", (house["description"] or "").lower())
        self.assertNotIn("amh.com", (house["description"] or "").lower())

    def test_amh_photo_download_uses_referer_and_blocks_ssrf(self):
        token = self.login()
        amh_urls = [
            "https://cdn.amh.com/fl14840/house/image-1-1976x1485.jpg",
            "https://cdn.amh.com/fl14840/house/image-2-3300x2475.jpeg",
        ]
        report = self._report([
            self._report_property(
                1,
                "10023 Reagan Dairy Trail, Bradenton, FL",
                "Bradenton",
                "34212",
                rent="$2,895",
                state="FL",
                extras={
                    "PRIMARY_IMAGE_URL": amh_urls[0],
                    "ALL_IMAGE_URLS": " | ".join(amh_urls + ["https://photos.zillowstatic.com/fp/skip-p_e.jpg"]),
                    "VIRTUAL_TOUR_3D_URLS": "https://www.insidemaps.com/app/walkthrough-tour/?p=3OZjD2WrU8",
                },
            )
        ]).replace("STATE: California", "STATE: Florida")
        seen = []

        def fake_ok(req, timeout=10):
            url = req.full_url if hasattr(req, "full_url") else req.get_full_url()
            headers = {key.lower(): value for key, value in req.headers.items()}
            self.assertIn("mozilla", (headers.get("user-agent") or "").lower())
            self.assertEqual(headers.get("referer"), "https://www.amh.com/")
            seen.append(url)
            return FakeResponse(TINY_PNG, content_type="image/png")

        with patch("app.urlopen", side_effect=fake_ok):
            imported = self.client.post(
                "/api/admin/import",
                headers=self.auth(token),
                json={"text": report, "status": "pending"},
            )
        self.assertEqual(imported.status_code, 201, imported.get_json())
        house = imported.get_json()["created"][0]["house"]
        self.assertEqual(house["photo_urls"], amh_urls)
        self.assertEqual(imported.get_json()["created"][0]["photos_downloaded"], 2)
        self.assertEqual(sorted(seen), sorted(amh_urls))
        self.assertEqual(house["virtual_tour_url"], "https://www.insidemaps.com/app/walkthrough-tour/?p=3OZjD2WrU8")

        blocked = self.client.post(
            f"/api/admin/houses/{house['id']}/photos",
            headers=self.auth(token),
            json={"url": "http://127.0.0.1/secret.png"},
        )
        self.assertEqual(blocked.status_code, 200, blocked.get_json())
        self.assertEqual(blocked.get_json()["photos_downloaded"], 0)
        self.assertTrue(blocked.get_json()["photos_skipped"])

    def _tiny_jpeg(self):
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (16, 10), (196, 112, 64)).save(buf, format="JPEG", quality=85)
        return buf.getvalue()

    def _wait_for_photos(self, token, house_id, timeout=8):
        deadline = time.time() + timeout
        house = None
        while time.time() < deadline:
            house = self.client.get(f"/api/admin/houses/{house_id}", headers=self.auth(token)).get_json()["house"]
            if house.get("photos"):
                return house
            time.sleep(0.05)
        return house

    def test_amh_octet_stream_jpeg_is_cached_locally(self):
        token = self.login()
        jpeg = self._tiny_jpeg()
        image_url = "https://cdn.amh.com/fl00047/83d2eb6e-6b05-45b2-9015-f1222e6f65dc/image-1-3000x2000.jpg"
        report = self._report([
            self._report_property(
                1,
                "410 Palm Ave, Tampa, FL",
                "Tampa",
                "33602",
                rent="$2,450",
                state="FL",
                extras={
                    "PRIMARY_IMAGE_URL": image_url,
                    "ALL_IMAGE_URLS": image_url,
                    "PRIMARY_LISTING_URL": "https://www.amh.com/p/fl/tampa/410-palm-ave",
                    "VIRTUAL_TOUR_3D_URLS": "https://www.insidemaps.com/app/walkthrough-tour/?p=abc123",
                },
            )
        ]).replace("STATE: California", "STATE: Florida")

        def fake_amh(req, timeout=10):
            url = req.full_url if hasattr(req, "full_url") else req.get_full_url()
            self.assertIn("cdn.amh.com", url)
            return FakeResponse(jpeg, content_type="application/octet-stream")

        with patch("app.urlopen", side_effect=fake_amh):
            imported = self.client.post(
                "/api/admin/import",
                headers=self.auth(token),
                json={"text": report, "status": "pending"},
            )
        self.assertEqual(imported.status_code, 201, imported.get_json())
        house = imported.get_json()["created"][0]["house"]
        self.assertEqual(imported.get_json()["created"][0]["photos_downloaded"], 1)
        self.assertEqual(len(house["photos"]), 1)
        photo = house["photos"][0]
        self.assertTrue(photo["url"].startswith("/api/uploads/"))
        self.assertTrue(photo["filename"].endswith(".jpg"))
        saved = Path(self.app.config["UPLOAD_DIR"]) / photo["filename"]
        self.assertTrue(saved.exists())
        self.assertTrue(saved.read_bytes().startswith(b"\xff\xd8\xff"))
        served = self.client.get(photo["url"])
        self.assertEqual(served.status_code, 200)
        self.assertIn("image/jpeg", served.headers.get("Content-Type", ""))

        garbage = self.client.post(
            f"/api/admin/houses/{house['id']}/photos",
            headers=self.auth(token),
            json={"url": "https://cdn.amh.com/fl00047/not-an-image.jpg"},
        )
        self.assertEqual(garbage.status_code, 200, garbage.get_json())

        def fake_garbage(req, timeout=10):
            return FakeResponse(b"this is not an image file", content_type="application/octet-stream")

        with patch("app.urlopen", side_effect=fake_garbage):
            rejected = self.client.post(
                f"/api/admin/houses/{house['id']}/photos",
                headers=self.auth(token),
                json={"url": "https://cdn.amh.com/fl00047/garbage-bytes.jpg"},
            )
        self.assertEqual(rejected.status_code, 200, rejected.get_json())
        self.assertEqual(rejected.get_json()["photos_downloaded"], 0)
        self.assertTrue(rejected.get_json()["photos_skipped"])
        self.assertEqual(len(rejected.get_json()["house"]["photos"]), 1)

    def test_public_listing_never_leaks_external_image_urls(self):
        token = self.login()
        jpeg = self._tiny_jpeg()
        urls = [
            "https://cdn.amh.com/fl00047/house/image-1-3000x2000.jpg",
            "https://cdn.amh.com/fl00047/house/image-2-3000x2000.jpg",
        ]
        report = self._report([
            self._report_property(
                1,
                "88 Bayshore Blvd, Tampa, FL",
                "Tampa",
                "33606",
                rent="$2,700",
                state="FL",
                extras={
                    "PRIMARY_IMAGE_URL": urls[0],
                    "ALL_IMAGE_URLS": " | ".join(urls),
                    "PRIMARY_LISTING_URL": "https://www.amh.com/p/fl/tampa/88-bayshore",
                    "VIRTUAL_TOUR_3D_URLS": "NONE",
                },
            )
        ]).replace("STATE: California", "STATE: Florida")

        def fake_amh(req, timeout=10):
            return FakeResponse(jpeg, content_type="application/octet-stream")

        with patch("app.urlopen", side_effect=fake_amh):
            imported = self.client.post(
                "/api/admin/import",
                headers=self.auth(token),
                json={"text": report, "status": "pending"},
            )
        self.assertEqual(imported.status_code, 201, imported.get_json())
        house_id = imported.get_json()["created"][0]["house"]["id"]
        published = self._publish_admin_house(token, house_id)
        self.assertEqual(published["status"], "public")
        public_house = self.client.get(f"/api/houses/{house_id}").get_json()["house"]
        public_blob = json.dumps(public_house)
        self.assertNotIn("cdn.amh.com", public_blob)
        self.assertNotIn("amh.com", public_blob)
        self.assertNotIn("photo_urls", public_house)
        self.assertTrue(public_house["photos"])
        for photo in public_house["photos"]:
            self.assertTrue(photo["url"].startswith("/api/uploads/"))
            self.assertNotIn("source_url", photo)
        self.assertTrue(public_house["cover_url"].startswith("/api/uploads/"))
        listing = self.client.get("/api/houses").get_json()
        self.assertNotIn("cdn.amh.com", json.dumps(listing))
        share = self.client.get("/share/" + house_id)
        self.assertEqual(share.status_code, 200)
        share_html = share.get_data(as_text=True)
        self.assertNotIn("cdn.amh.com", share_html)
        self.assertIn("/api/uploads/", share_html)

    def test_duplicate_image_urls_reuse_cached_files(self):
        token = self.login()
        jpeg = self._tiny_jpeg()
        image_url = "https://cdn.amh.com/fl00047/house/reuse-image-1-3000x2000.jpg"
        created = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={"title": "Dedup house", "address": "9 Cache Ln", "city": "Tampa", "state": "FL", "status": "pending"},
        )
        house_id = created.get_json()["house"]["id"]
        fetches = {"n": 0}

        def fake_amh(req, timeout=10):
            fetches["n"] += 1
            return FakeResponse(jpeg, content_type="application/octet-stream")

        with patch("app.urlopen", side_effect=fake_amh):
            first = self.client.post(
                f"/api/admin/houses/{house_id}/photos",
                headers=self.auth(token),
                json={"url": image_url},
            )
            second = self.client.post(
                f"/api/admin/houses/{house_id}/photos",
                headers=self.auth(token),
                json={"photo_urls": [image_url, image_url]},
            )
        self.assertEqual(first.status_code, 200, first.get_json())
        self.assertEqual(first.get_json()["photos_downloaded"], 1)
        self.assertEqual(second.status_code, 200, second.get_json())
        self.assertEqual(second.get_json()["photos_downloaded"], 0)
        photos = second.get_json()["house"]["photos"]
        self.assertEqual(len(photos), 1)
        files = [path for path in Path(self.app.config["UPLOAD_DIR"]).iterdir() if path.is_file() and path.suffix in {".jpg", ".png", ".webp", ".gif"}]
        self.assertEqual(len(files), 1)
        self.assertEqual(fetches["n"], 1)

        other = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={"title": "Dedup house 2", "address": "11 Cache Ln", "city": "Tampa", "state": "FL", "status": "pending"},
        )
        other_id = other.get_json()["house"]["id"]
        with patch("app.urlopen", side_effect=fake_amh):
            reused = self.client.post(
                f"/api/admin/houses/{other_id}/photos",
                headers=self.auth(token),
                json={"url": image_url},
            )
        self.assertEqual(reused.get_json()["photos_downloaded"], 1)
        self.assertEqual(reused.get_json()["house"]["photos"][0]["filename"], photos[0]["filename"])
        files_after = [path for path in Path(self.app.config["UPLOAD_DIR"]).iterdir() if path.is_file() and path.suffix in {".jpg", ".png", ".webp", ".gif"}]
        self.assertEqual(len(files_after), 1)
        self.assertEqual(fetches["n"], 1)

    def test_partial_image_failures_do_not_fail_import_or_batch(self):
        token = self.login()
        jpeg = self._tiny_jpeg()
        good = "https://cdn.amh.com/fl00047/house/good-3000x2000.jpg"
        bad = "https://cdn.amh.com/fl00047/house/missing-3000x2000.jpg"
        report = self._report([
            self._report_property(
                1,
                "21 Oak St, Orlando, FL",
                "Orlando",
                "32801",
                rent="$2,300",
                state="FL",
                extras={"PRIMARY_IMAGE_URL": good, "ALL_IMAGE_URLS": f"{good} | {bad}"},
            ),
            self._report_property(
                2,
                "22 Oak St, Orlando, FL",
                "Orlando",
                "32801",
                rent="$2,350",
                state="FL",
                extras={"PRIMARY_IMAGE_URL": bad, "ALL_IMAGE_URLS": bad},
            ),
        ]).replace("STATE: California", "STATE: Florida")

        def fake_mixed(req, timeout=10):
            url = req.full_url if hasattr(req, "full_url") else req.get_full_url()
            if "good-3000x2000" in url:
                return FakeResponse(jpeg, content_type="application/octet-stream")
            raise OSError("cdn timeout")

        with patch("app.urlopen", side_effect=fake_mixed):
            imported = self.client.post(
                "/api/admin/import",
                headers=self.auth(token),
                json={"text": report, "status": "pending"},
            )
        self.assertEqual(imported.status_code, 201, imported.get_json())
        payload = imported.get_json()
        self.assertEqual(payload["count"], 2)
        first = payload["created"][0]
        second = payload["created"][1]
        self.assertEqual(first["photos_downloaded"], 1)
        self.assertTrue(first["photos_skipped"])
        self.assertEqual(second["photos_downloaded"], 0)
        self.assertTrue(second["no_images_found"])
        pending = self.client.get("/api/admin/houses?status=pending", headers=self.auth(token)).get_json()["houses"]
        addresses = {house["address"] for house in pending}
        self.assertTrue(any(address.startswith("21 Oak St, Orlando, FL") for address in addresses))
        self.assertTrue(any(address.startswith("22 Oak St, Orlando, FL") for address in addresses))

    def test_large_batch_ingest_and_accept_stay_responsive_and_keep_schema(self):
        token = self.login()
        jpeg = self._tiny_jpeg()
        properties = []
        for index in range(1, 13):
            urls = [
                f"https://cdn.amh.com/fl00047/batch/{index}/image-{photo}-3000x2000.jpg"
                for photo in range(1, 5)
            ]
            properties.append(
                self._report_property(
                    index,
                    f"{100 + index} Batch Ave, Jacksonville, FL",
                    "Jacksonville",
                    "32202",
                    rent="$2,200",
                    state="FL",
                    extras={
                        "PRIMARY_IMAGE_URL": urls[0],
                        "ALL_IMAGE_URLS": " | ".join(urls),
                        "PRIMARY_LISTING_URL": f"https://www.amh.com/p/fl/jacksonville/{100 + index}-batch-ave",
                        "VIRTUAL_TOUR_3D_URLS": "https://www.insidemaps.com/app/walkthrough-tour/?p=batch",
                    },
                )
            )
        report = self._report(properties).replace("STATE: California", "STATE: Florida")
        self.assertIn("===BEGIN_CALIFORNIA_RENTAL_REPORT===", report)
        self.assertIn("PRIMARY_IMAGE_URL:", report)
        self.assertIn("ALL_IMAGE_URLS:", report)
        self.assertIn("VIRTUAL_TOUR_3D_URLS:", report)
        self.assertIn("[SECTION_07_MEDIA_AND_VIRTUAL_TOURS]", report)

        push = self._push_config(token)
        fetches = {"n": 0}

        def fake_amh(req, timeout=10):
            fetches["n"] += 1
            return FakeResponse(jpeg, content_type="application/octet-stream")

        started = time.time()
        with patch("app.urlopen", side_effect=fake_amh):
            queued = self.client.post(
                "/api/ingest/" + push["token"],
                data=report,
                content_type="text/plain",
            )
        ingest_elapsed = time.time() - started
        self.assertEqual(queued.status_code, 201, queued.get_json())
        self.assertEqual(queued.get_json()["houses_detected"], 12)
        self.assertEqual(queued.get_json()["status"], "pending")
        self.assertEqual(fetches["n"], 0)
        self.assertLess(ingest_elapsed, 5)

        json_queued = self.client.post(
            "/api/ingest",
            headers={"X-OpenPorch-Push-Token": push["token"], "Content-Type": "application/json"},
            json={"report_text": report.replace("101 Batch Ave", "201 Batch Ave"), "source_label": "Authy"},
        )
        self.assertEqual(json_queued.status_code, 201, json_queued.get_json())

        self.app.config["IMAGE_CACHE_ASYNC"] = True
        started = time.time()
        with patch("app.urlopen", side_effect=fake_amh):
            accepted = self.client.post(
                f"/api/admin/push-requests/{queued.get_json()['request_id']}/accept",
                headers=self.auth(token),
                json={},
            )
            accept_elapsed = time.time() - started
            self.assertEqual(accepted.status_code, 200, accepted.get_json())
            payload = accepted.get_json()
            self.assertEqual(payload["count"], 12)
            self.assertEqual(payload["status"], "accepted")
            self.assertLess(accept_elapsed, 5)
            first_house = payload["created"][0]["house"]
            self.assertEqual(first_house["city"], "Jacksonville")
            self.assertEqual(first_house["state"], "FL")
            self.assertEqual(first_house["virtual_tour_url"], "https://www.insidemaps.com/app/walkthrough-tour/?p=batch")
            self.assertTrue(first_house["photo_urls"])
            self.assertTrue(all(url.startswith("https://cdn.amh.com/") for url in first_house["photo_urls"]))
            cached = self._wait_for_photos(token, first_house["id"], timeout=10)
            self.assertTrue(cached["photos"])
            for photo in cached["photos"]:
                self.assertTrue(photo["url"].startswith("/api/uploads/"))
            published = self._publish_admin_house(token, first_house["id"])
            public_house = self.client.get("/api/houses/" + first_house["id"]).get_json()["house"]
            self.assertEqual(published["status"], "public")
            self.assertNotIn("cdn.amh.com", json.dumps(public_house))
            self.assertTrue(public_house["photos"][0]["url"].startswith("/api/uploads/"))

    def _large_jpeg(self, size=(960, 640)):
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", size, (176, 92, 58)).save(buf, format="JPEG", quality=88)
        return buf.getvalue()

    def test_compact_list_payloads_gzip_and_detail_compatibility(self):
        token = self.login()
        created = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={
                "title": "Compact payload house",
                "address": "400 Compact Ave",
                "city": "Tampa",
                "state": "FL",
                "zip_code": "33602",
                "rent_price": 2800,
                "beds": 3,
                "baths": 2,
                "description": "A long description that should stay off the compact list payload. " * 20,
                "amenities": ["Yard", "Featured"],
                "status": "delisted",
            },
        )
        self.assertEqual(created.status_code, 201, created.get_json())
        house_id = created.get_json()["house"]["id"]
        upload = self.client.post(
            f"/api/admin/houses/{house_id}/photos",
            headers=self.auth(token),
            data={"photo": (io.BytesIO(self._large_jpeg()), "front.jpg")},
            content_type="multipart/form-data",
        )
        self.assertEqual(upload.status_code, 200, upload.get_json())
        self.client.post(
            f"/api/admin/houses/{house_id}/status",
            headers=self.auth(token),
            json={"status": "public"},
        )

        compact = self.client.get("/api/houses")
        self.assertEqual(compact.status_code, 200)
        compact_house = compact.get_json()["houses"][0]
        self.assertEqual(compact_house["id"], house_id)
        self.assertTrue(compact_house["cover_url"].startswith("/api/uploads/"))
        self.assertEqual(compact_house["photo_count"], 1)
        self.assertNotIn("photos", compact_house)
        self.assertNotIn("description", compact_house)
        self.assertNotIn("amenities", compact_house)
        self.assertNotIn("rent_comparisons", compact_house)
        self.assertLess(len(compact.get_data()), 4000)

        full = self.client.get("/api/houses?full=1").get_json()["houses"][0]
        self.assertTrue(full["photos"])
        self.assertIn("description", full)
        self.assertGreater(len(json.dumps(full)), len(json.dumps(compact_house)))

        detail = self.client.get(f"/api/houses/{house_id}").get_json()["house"]
        self.assertTrue(detail["photos"])
        self.assertIn("description", detail)
        self.assertEqual(detail["cover_url"], compact_house["cover_url"])

        admin_compact = self.client.get("/api/admin/houses", headers=self.auth(token)).get_json()["houses"][0]
        self.assertEqual(admin_compact["photo_count"], 1)
        self.assertNotIn("photos", admin_compact)
        admin_full = self.client.get("/api/admin/houses?full=1", headers=self.auth(token)).get_json()["houses"][0]
        self.assertTrue(admin_full["photos"])
        admin_detail = self.client.get(f"/api/admin/houses/{house_id}", headers=self.auth(token)).get_json()["house"]
        self.assertTrue(admin_detail["photos"])

        showcase = self.client.get("/api/houses/showcase").get_json()["houses"][0]
        self.assertNotIn("photos", showcase)
        self.assertIn("cover_url", showcase)

        gzip_res = self.client.get("/api/houses", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(gzip_res.status_code, 200)
        self.assertEqual(gzip_res.headers.get("Content-Encoding"), "gzip")
        self.assertIn("Accept-Encoding", gzip_res.headers.get("Vary", ""))
        import gzip as gzip_lib
        decoded = json.loads(gzip_lib.decompress(gzip_res.get_data()).decode("utf-8"))
        self.assertEqual(decoded["count"], 1)
        self.assertLess(len(gzip_res.get_data()), len(compact.get_data()))

        signup = self.client.post("/api/users/signup", json={"email": "saved-compact@example.com", "password": "save-pass-1"})
        self.assertEqual(signup.status_code, 201, signup.get_json())
        user_token = signup.get_json()["token"]
        saved = self.client.post("/api/users/saved-houses", headers=self.auth(user_token), json={"house_id": house_id})
        self.assertEqual(saved.status_code, 201, saved.get_json())
        saved_list = self.client.get("/api/users/saved-houses", headers=self.auth(user_token)).get_json()["houses"][0]
        self.assertNotIn("photos", saved_list)
        self.assertEqual(saved_list["photo_count"], 1)

    def test_upload_thumbnails_and_immutable_cache_headers(self):
        token = self.login()
        created = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={"title": "Thumb house", "address": "12 Thumb St", "city": "Orlando", "status": "pending"},
        )
        house_id = created.get_json()["house"]["id"]
        original = self._large_jpeg((1200, 800))
        upload = self.client.post(
            f"/api/admin/houses/{house_id}/photos",
            headers=self.auth(token),
            data={"photo": (io.BytesIO(original), "yard.jpg")},
            content_type="multipart/form-data",
        )
        self.assertEqual(upload.status_code, 200, upload.get_json())
        photo = upload.get_json()["house"]["photos"][0]
        original_res = self.client.get(photo["url"])
        self.assertEqual(original_res.status_code, 200)
        self.assertIn("max-age=31536000", original_res.headers.get("Cache-Control", ""))
        self.assertIn("immutable", original_res.headers.get("Cache-Control", ""))
        etag = original_res.headers.get("ETag")
        self.assertTrue(etag)
        cached = self.client.get(photo["url"], headers={"If-None-Match": etag})
        self.assertEqual(cached.status_code, 304)

        thumb = self.client.get(photo["url"] + "?w=600")
        self.assertEqual(thumb.status_code, 200)
        self.assertIn(thumb.headers.get("Content-Type"), {"image/webp", "image/jpeg"})
        self.assertLess(len(thumb.get_data()), len(original_res.get_data()))
        self.assertIn("max-age=31536000", thumb.headers.get("Cache-Control", ""))
        self.assertIn("immutable", thumb.headers.get("Cache-Control", ""))
        thumb_etag = thumb.headers.get("ETag")
        thumb_cached = self.client.get(photo["url"] + "?w=600", headers={"If-None-Match": thumb_etag})
        self.assertEqual(thumb_cached.status_code, 304)

        again = self.client.get(photo["url"] + "?w=600")
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.get_data(), thumb.get_data())

        fallback = self.client.get(photo["url"] + "?w=not-a-width")
        self.assertEqual(fallback.status_code, 200)
        self.assertEqual(fallback.get_data(), original_res.get_data())

    def test_frontend_listing_fetch_uses_mobile_safe_timeout(self):
        root = Path(__file__).resolve().parent.parent
        app_js = (root / "app.js").read_text(encoding="utf-8")
        admin_js = (root / "admin.js").read_text(encoding="utf-8")
        self.assertIn("FETCH_TIMEOUT_MS = 60000", app_js)
        self.assertIn("FETCH_TIMEOUT_MS = 60000", admin_js)
        self.assertIn("AbortController", app_js)
        self.assertIn("AbortController", admin_js)
        self.assertNotIn("FETCH_TIMEOUT_MS = 5000", app_js)
        self.assertNotIn("FETCH_TIMEOUT_MS = 8000", admin_js)
        self.assertIn("/api/houses?compact=1", app_js)
        self.assertIn("loading=\"lazy\"", app_js)
        self.assertIn("listing-more", (root / "index.html").read_text(encoding="utf-8"))
        self.assertIn("compact=1", admin_js)
        self.assertIn("pending-photo-status", (root / "admin" / "index.html").read_text(encoding="utf-8"))
        self.assertIn("Downloading photos in background", admin_js)
        self.assertIn("you can publish now", admin_js)

    def test_existing_houses_backfill_deposit_to_rent(self):
        token = self.login()
        pending = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={"title": "Pending deposit drift", "address": "70 Review St", "city": "Fresno", "rent_price": 2400, "status": "pending"},
        )
        listed = self.client.post(
            "/api/admin/houses",
            headers=self.auth(token),
            json={"title": "Listed deposit drift", "address": "71 List St", "city": "Fresno", "rent_price": 2600, "status": "delisted"},
        )
        self.assertEqual(pending.status_code, 201, pending.get_json())
        self.assertEqual(listed.status_code, 201, listed.get_json())
        pending_id = pending.get_json()["house"]["id"]
        listed_id = listed.get_json()["house"]["id"]
        conn = sqlite3.connect(self.app.config["DATABASE"])
        conn.execute("UPDATE houses SET deposit = 900 WHERE id = ?", (pending_id,))
        conn.execute("UPDATE houses SET deposit = 1100 WHERE id = ?", (listed_id,))
        conn.commit()
        conn.close()

        restarted = create_app(
            {
                "TESTING": True,
                "DATA_DIR": self.app.config["DATA_DIR"],
                "UPLOAD_DIR": self.app.config["UPLOAD_DIR"],
                "DATABASE": self.app.config["DATABASE"],
                "SECRET_KEY": "test-secret-key",
                "ADMIN_PASSWORD": "test-admin-password",
                "GEMINI_API_KEY": "test-gemini-key",
                "GEMINI_PACE_SECONDS": 0,
            }
        )
        client = restarted.test_client()
        login = client.post("/api/admin/login", json={"password": "test-admin-password"})
        self.assertEqual(login.status_code, 200, login.get_json())
        headers = self.auth(login.get_json()["token"])
        pending_house = client.get(f"/api/admin/houses/{pending_id}", headers=headers).get_json()["house"]
        listed_house = client.get(f"/api/admin/houses/{listed_id}", headers=headers).get_json()["house"]
        self.assertEqual(pending_house["deposit"], 2400)
        self.assertEqual(listed_house["deposit"], 2600)
        public_id = listed_id
        client.post(f"/api/admin/houses/{public_id}/status", headers=headers, json={"status": "public"})
        public_house = client.get(f"/api/houses/{public_id}").get_json()["house"]
        self.assertEqual(public_house["deposit"], 2600)

    def test_push_accept_sets_deposit_to_reviewed_rent(self):
        admin = self.login()
        self._enable_auto_price_review(admin)
        push = self._push_config(admin)
        report = self._report([
            self._report_property(
                1,
                "80 Deposit Push, Sacramento, CA",
                "Sacramento",
                "95814",
                rent="$3,600",
                extras={"SECURITY_DEPOSIT_USD": "$1,200"},
            ),
        ])
        queued = self.client.post("/api/ingest/" + push["token"], data=report, content_type="text/plain")
        self.assertEqual(queued.status_code, 201, queued.get_json())
        preview = self.client.get("/api/admin/push-requests?status=pending", headers=self.auth(admin)).get_json()
        self.assertNotIn("deposit", preview["requests"][0]["houses"][0])
        with patch("price_review.random.choice", return_value=100):
            accepted = self.client.post(
                f"/api/admin/push-requests/{queued.get_json()['request_id']}/accept",
                headers=self.auth(admin),
                json={},
            )
        self.assertEqual(accepted.status_code, 200, accepted.get_json())
        house = accepted.get_json()["created"][0]["house"]
        self.assertEqual(house["rent_price"], 3500)
        self.assertEqual(house["deposit"], 3500)

    def test_publish_while_photos_caching_keeps_background_download(self):
        token = self.login()
        self.app.config["IMAGE_CACHE_ASYNC"] = True
        jpeg = self._tiny_jpeg()
        release = threading.Event()
        started = threading.Event()
        image_url = "https://cdn.amh.com/fl00047/cache-publish/image-1-3000x2000.jpg"

        def fake_image(req, timeout=10):
            started.set()
            release.wait(timeout=8)
            return FakeResponse(jpeg, content_type="image/jpeg")

        report = self._report([
            self._report_property(
                1,
                "90 Cache Publish Ave, Tampa, FL",
                "Tampa",
                "33602",
                rent="$2,450",
                state="FL",
                extras={
                    "PRIMARY_IMAGE_URL": image_url,
                    "ALL_IMAGE_URLS": image_url,
                    "PRIMARY_LISTING_URL": "https://www.amh.com/p/fl/tampa/90-cache-publish-ave",
                },
            )
        ]).replace("STATE: California", "STATE: Florida")

        with patch("app.urlopen", side_effect=fake_image):
            imported = self.client.post(
                "/api/admin/import",
                headers=self.auth(token),
                json={"text": report, "status": "pending"},
            )
            self.assertEqual(imported.status_code, 201, imported.get_json())
            house = imported.get_json()["created"][0]["house"]
            house_id = house["id"]
            self.assertEqual(house["status"], "pending")
            self.assertEqual(house["image_cache_status"], "caching")
            self.assertFalse(house["photos"])
            self.assertTrue(started.wait(timeout=4))

            conn = sqlite3.connect(self.app.config["DATABASE"])
            job = conn.execute(
                "SELECT status FROM image_cache_jobs WHERE house_id = ? ORDER BY created_at DESC LIMIT 1",
                (house_id,),
            ).fetchone()
            conn.close()
            self.assertIsNotNone(job)
            self.assertIn(job[0], {"pending", "running"})

            published = self._publish_admin_house(token, house_id)
            self.assertEqual(published["status"], "public")
            self.assertEqual(published["image_cache_status"], "caching")

            conn = sqlite3.connect(self.app.config["DATABASE"])
            job_after = conn.execute(
                "SELECT status FROM image_cache_jobs WHERE house_id = ? ORDER BY created_at DESC LIMIT 1",
                (house_id,),
            ).fetchone()
            conn.close()
            self.assertIsNotNone(job_after)
            self.assertIn(job_after[0], {"pending", "running"})

            release.set()
            cached = self._wait_for_photos(token, house_id, timeout=10)
            self.assertTrue(cached["photos"])
            self.assertEqual(cached["image_cache_status"], "ready")
            public_house = self.client.get(f"/api/houses/{house_id}").get_json()["house"]
            self.assertEqual(public_house["status"], "public")
            self.assertTrue(public_house["photos"])
            self.assertTrue(public_house["photos"][0]["url"].startswith("/api/uploads/"))
            photo_res = self.client.get(public_house["photos"][0]["url"])
            self.assertEqual(photo_res.status_code, 200)
            self.assertTrue(photo_res.get_data())


if __name__ == "__main__":
    unittest.main()
