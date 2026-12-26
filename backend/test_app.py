"""Endpoint tests for the Openporch Homes API."""
from __future__ import annotations

import io
import json
import os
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

    def test_json_and_image_helpers(self):
        parsed = parse_json_payload("```json\n{\"city\": \"Napa\"}\n```")
        self.assertEqual(parsed["city"], "Napa")
        mime, ext = sniff_image(TINY_PNG)
        self.assertEqual(mime, "image/png")
        self.assertEqual(ext, ".png")


if __name__ == "__main__":
    unittest.main()
