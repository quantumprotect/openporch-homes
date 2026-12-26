"""Endpoint tests for the Openporch Homes API."""
from __future__ import annotations

import io
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import create_app, parse_json_payload, sniff_image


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


class PacificCrestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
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
        self.assertIn("California", settings["hero_headline"])
        self.assertEqual(settings["phone"], "(442) 439-3098")
        self.assertEqual(
            settings["office_address"],
            "Carmel-by-the-Sea, CA 93921 (Online Leasing Office — By Appointment)",
        )
        self.assertEqual(settings["signup_verification_mode"], "robot")
        self.assertNotIn("discord_webhook_url", settings)
        self.assertNotIn("admin_password_hash", settings)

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
        self.assertEqual(len(deleted.get_json()["house"]["photos"]), 1)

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
        self.assertEqual(len(payload["photos_skipped"]), 1)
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
            json={
                "full_name": "Ada Lovelace",
                "email": "ada@example.com",
                "phone": "949-555-0100",
                "house_id": house_id,
                "move_in_date": "2026-03-01",
                "lease_term": "12 months",
                "occupants": 2,
                "pets_details": "One cat",
                "employment": "Engineer",
                "monthly_income": "9000",
                "current_address": "Los Angeles, CA",
                "notes": "Looking for a quiet street.",
            },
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
        self.assertEqual(len(areas), 8)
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
        self.assertIn("100 Main St, Sacramento, CA", single.get_json()["prompt"])
        multi = self.client.post(
            "/api/admin/ai-prompt",
            headers=self.auth(token),
            json={"addresses": ["10 First St, Oakland, CA", "20 Second St, Berkeley, CA"]},
        )
        self.assertEqual(multi.get_json()["mode"], "multiple")
        self.assertIn("JSON array", multi.get_json()["prompt"])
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
                json={
                    "full_name": "Jordan Hale",
                    "email": "discord@example.com",
                    "phone": "831-555-0199",
                    "house_id": house_id,
                    "move_in_date": "2026-04-01",
                    "occupants": 2,
                },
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


if __name__ == "__main__":
    unittest.main()
