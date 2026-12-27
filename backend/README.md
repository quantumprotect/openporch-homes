# Openporch Homes API

Flask + SQLite backend for the Openporch Homes GitHub Pages frontend. Uses Flask, flask-cors, reportlab for application PDFs, and the Python standard library.

## Local run

```bash
cd backend
cp .env.example .env
# set ADMIN_PASSWORD, SECRET_KEY, and GEMINI_API_KEY in .env
# optional: GEMINI_API_KEYS as a comma-separated fallback list
# optional: DISCORD_WEBHOOK_URL, RESEND_API_KEY or BREVO_API_KEY or SMTP_*
python3 -m pip install -r requirements.txt
python3 app.py
```

The API listens on `http://127.0.0.1:5010` by default. Point the frontend `config.js` at that host while developing.

Public listings come only from houses an admin publishes. `/api/areas` returns Florida and California area metadata and live listing counts; it does not create inventory.

SQLite lives in `DATA_DIR` (default `backend/data/pcr.db`). Uploaded photos live in `UPLOAD_DIR` (default `backend/uploads/`). Both paths are gitignored.

## Tests

```bash
cd backend
python3 -m pytest -q test_app.py
```

## VPS (gunicorn)

```bash
cd backend
python3 -m pip install -r requirements.txt
export ADMIN_PASSWORD='...'
export SECRET_KEY='...'
export GEMINI_API_KEY='...'
export CORS_ORIGINS='https://openporch.homes,http://localhost:8000'
gunicorn -w 2 -b 127.0.0.1:5010 --timeout 120 wsgi:application
```

Application PDF downloads need **reportlab**. After pulling this update, run `python3 -m pip install -r requirements.txt` on the VPS before restarting gunicorn.

Put nginx or Caddy in front with TLS for `https://realty-api.axionswap.com`. Keep `DATA_DIR` and `UPLOAD_DIR` on persistent disk.

## PythonAnywhere

1. Upload the `backend/` folder.
2. Create a virtualenv and `pip install -r requirements.txt`.
3. In the Web tab, set the WSGI file to import `application` from `wsgi.py` (add the backend directory to `sys.path` if needed).
4. Set the same environment variables in the WSGI file or the PythonAnywhere environment UI. Do not commit `.env`.
5. Reload the web app.
6. Change the frontend `config.js` `API_BASE` to the PythonAnywhere URL.

## Migration notes

- Copy `data/pcr.db` and the `uploads/` directory with the app.
- Keep `SECRET_KEY` stable so existing admin tokens remain valid until they expire.
- Update `CORS_ORIGINS` to the live frontend origin, for example `https://openporch.homes`.
- Update `config.js` if the API host changes.
- After pulling this update, restart gunicorn so the new endpoints and `view_count` column migration run. Keep `backend/site_design.json` with the backend. No sample listings are seeded.
- New public endpoints: `/api/areas`, `/api/geo`, `/api/houses/showcase`.
- New admin endpoints: `/api/admin/houses/bulk-approve`, `/api/admin/houses/bulk-status`, `/api/admin/ai-prompt`, `/api/admin/import`.
- `/api/admin/ai-prompt` now returns the Florida and California rental `.txt` report prompt. `/api/admin/import` accepts pasted JSON, a pasted `.txt` report, or a `.txt` file upload, and can send houses to pending review or the unlisted house list.
- Gemini lookup now requests that same `.txt` report, skips thought parts, and allows a larger output budget. Keep `GEMINI_API_KEY` set. Optional: `GEMINI_API_KEYS` (comma-separated fallback keys), `GEMINI_TIMEOUT_SECONDS` (default 120), `GEMINI_MAX_OUTPUT_TOKENS` (default 16384), `LOG_LEVEL`.
- Existing SQLite databases gain a `gemini_api_keys` table automatically on startup. `GEMINI_API_KEY` and `GEMINI_API_KEYS` are seeded into that table if they are not already stored. Lookups keep using the active key until it hits quota or HTTP 429, then switch to the next key and stay on it. Admin → Site & Contact Settings can add, mask, reorder, activate, and delete keys. Full keys are never returned by the API.
- Restart gunicorn with `--timeout 120` (or higher) so grounded lookups are not killed by the default 30-second worker timeout. If nginx or Caddy sits in front, raise `proxy_read_timeout` to match.
- If nginx or Caddy sits in front of gunicorn, forward `CF-Connecting-IP` or `X-Forwarded-For` so visitor location lookup can see the real client IP.
- Existing SQLite databases gain a `view_count` column automatically on startup.
- Existing SQLite databases also gain a `virtual_tour_enabled` column. Houses with a valid `http(s)` virtual tour URL are enabled; houses without a tour link stay off.
- Import, Gemini lookup, Incoming Push accept, and admin listing photo URLs download `PRIMARY_IMAGE_URL` / `ALL_IMAGE_URLS` into local uploads. `POST /api/ingest/<token>` only queues the report and never downloads images, so large Florida AMH batches stay under proxy timeouts. Mixed photo URLs are reduced to one source, preferring AMH listing photos (`amh.com` / `cdn.amh.com`), then Zillow, then Redfin, then Rent.com, then the largest remaining source, and up to 40 images from that source are downloaded with browser-like headers. CDN responses such as `cdn.amh.com` that return `Content-Type: application/octet-stream` are accepted when the file bytes are a real JPEG/PNG/WebP/GIF. Image fetches reject local, private, and metadata URLs, skip individual bad URLs without failing the listing, reuse cached files by URL hash, and store optimized local copies. Public APIs and share pages serve only `/api/uploads/...` URLs. Large accept/import batches cache photos in a background worker; listings stay usable while photos finish. Failed or missing image URLs do not block house creation; Admin shows **No images found** so photos can be added later. Existing SQLite databases gain `image_cache`, `image_cache_jobs`, and `houses.image_cache_status` automatically on startup. Optional: `IMAGE_CACHE_WORKERS` (default 8), `IMAGE_CACHE_INLINE_LIMIT` (default 48).
- Gemini lookup and `/api/admin/ai-prompt` route by state. Florida uses `florida_amh_rental_report_prompt.txt` (amh.com listing details, photos, and 3D tour; other sites only for Compare Rent). California uses the previous `california_rental_report_prompt.txt` (Zillow / Redfin / Rent.com). AMH / amh.com / American Homes 4 Rent is still stripped from renter-facing text and excluded from `rent_comparisons` on every listing.
- Set `PUBLIC_SITE_URL` to the live frontend origin, for example `https://openporch.homes/`. Share links are served from the API at `/share/<house_id>` so Facebook and other crawlers can read Open Graph tags. Human visitors are sent on to `PUBLIC_SITE_URL?house=<house_id>`.
- New public account endpoints: `/api/users/signup`, `/api/users/login`, `/api/users/logout`, `/api/users/me`, `/api/users/saved-houses`.
- Website theme and Holiday Special Rental Offer banner settings live in SQLite `site_settings` (mirrored in `settings`). Public `GET /api/site-settings` and `GET /api/settings` return `website_theme` (`default` or `christmas`) and `holiday_promo_banner` (`1` by default). Admins update them with `PUT` or `POST /api/admin/site-settings`. Restart gunicorn after pulling so the table is created on startup.
- Existing SQLite databases gain a `rent_comparisons_json` column automatically on startup. Public and admin house APIs expose `rent_comparisons` as `{source, price, url?}`. Restart gunicorn after pulling so the migration runs.
- Keep `backend/logo.svg`, `backend/favicon-32.png`, `backend/apple-touch-icon.png`, and `backend/favicon.ico` with the API so `/share/<house_id>` pages can serve the Openporch Homes logo as the browser tab and phone bookmark icon.
- After pulling the application form builder, run `python3 -m pip install -r requirements.txt` so **reportlab** (and Pillow) are installed, then restart gunicorn. Existing SQLite databases gain `answers_json`, `attachments_json`, and `form_snapshot_json` on `applications`, plus an `application_form_schema` table, automatically on startup. Uploaded application files live under `UPLOAD_DIR/applications/<application_id>/`.
- New public endpoints: `GET /api/application-form`. `POST /api/applications` still accepts the original JSON body and now also accepts `multipart/form-data` with dynamic answers and file uploads.
- New admin endpoints: `GET`/`PUT`/`POST /api/admin/application-form`, `GET /api/admin/applications/<id>/pdf`, `GET /api/admin/applications/<id>/files/<filename>`, and `POST /api/admin/applications/export-zip`.
- If the saved application form is still the original untouched default (`full_name`, `notes`, and the other original fields), startup upgrades it to the current Hightower-based default. Customized forms stay as saved. Admin → Application Form Builder can still edit, reorder, add, or remove fields, and **Reset to Default Template** restores the current default.
- Auto Price Review settings live in SQLite `site_settings`: `auto_price_review_enabled` (default `0`), `auto_price_review_mode` (`subtract` or `add`), `auto_price_review_step` (`50` or `100`), `auto_price_review_min`, `auto_price_review_max`, `auto_price_review_floor_min` (default `1800`), and `auto_price_review_floor_max` (default `1950`). Admins read them with `GET /api/admin/settings` or `GET /api/admin/site-settings` and update them with `PUT /api/admin/settings` or `PUT`/`POST /api/admin/site-settings`. These keys stay off the public settings APIs. When enabled, newly created houses keep the reported official rent as the base, then get one random official-rent adjustment in clean step amounts. If that reviewed rent is below the fallback minimum, a clean `$50`/`$100` amount inside the fallback range is picked instead. `rent_comparisons_json` is left unchanged. Newly added houses also set the security deposit equal to the final official rent. Existing SQLite databases gain `price_review_base_rent` and `price_review_adjustment` on `houses` automatically on startup. Restart gunicorn after pulling so the migration runs.
- Duplicate checks: admin `GET`/`POST /api/admin/houses/check-duplicate` (also `/api/houses/check-duplicate`) compare normalized addresses against every house and report whether a match is on the **House List** or **Review List**. Lookup, import, and manual create responses include `is_duplicate`, `matches`, and `duplicate_warning`.
- Share redirects use clean public URLs with no `.html` suffix.
- Incoming Push: SQLite gains a `push_requests` table on startup. `site_settings` stores rotatable `ai_push_token` and `ai_push_enabled` (default on). Admins manage this with `GET`/`POST /api/admin/push-config`, `GET /api/admin/push-requests`, `POST /api/admin/push-requests/fetch-url`, `POST /api/admin/push-requests/from-link`, `POST /api/admin/push-requests/<id>/accept`, `POST /api/admin/push-requests/<id>/reject`, and `DELETE /api/admin/push-requests/<id>`. Agentic AIs can `POST /api/ingest/<token>` or `POST /api/ingest` with `X-OpenPorch-Push-Token` / `Authorization: Bearer`. Every ingest stays `pending` until an admin Accepts it into Review. Optional `PUBLIC_API_URL` sets the copied ingest endpoint; otherwise the request host is used. Restart gunicorn after pulling so the table and token are created.
- Public discovery endpoints: `GET /robots.txt`, `GET /sitemap.xml`, and `GET /llms.txt`. The sitemap lists the public homepage and every published `/share/<house_id>` page. Share pages include Open Graph tags and Schema.org listing data. Restart gunicorn after pulling so these routes are served.
- Listing performance: `GET /api/houses`, `GET /api/houses/showcase`, `GET /api/admin/houses`, and `GET /api/users/saved-houses` now return compact card payloads by default (`cover_url`, `photo_count`, and the fields used for search/filter/sort). Pass `?full=1` to restore the previous full nested `photos` arrays. Detail routes such as `GET /api/houses/<id>` and `GET /api/admin/houses/<id>` stay full. JSON/text responses gzip when the client sends `Accept-Encoding: gzip`. `/api/uploads/<filename>?w=600` serves a cached WebP/JPEG thumbnail, with fallback to the original file. Upload responses send `Cache-Control: public, max-age=31536000, immutable` plus `ETag` / `304`. Restart gunicorn after pulling so thumbnail generation and compression are active. Pillow is already listed in `requirements.txt`.
