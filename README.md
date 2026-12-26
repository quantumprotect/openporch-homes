# Openporch Homes

Florida and California residential rental listings site with a zero-build HTML/CSS/JS frontend and a portable Flask + SQLite backend.

- Public site: https://openporch.homes/
- Admin dashboard: `/admin/` (GitHub Pages also accepts `/admin`)
- API config: `config.js`
- Backend: `backend/`

## Frontend (GitHub Pages)

Serve the repository root. GitHub Pages publishes `main` `/` at `https://openporch.homes/` via the root `CNAME` file. For local development:

```bash
python3 -m http.server 8000
```

On localhost, `config.js` points the site at `http://127.0.0.1:5010`. For production, set `API_BASE` to the deployed API host.

House and neighborhood photography in `site-design.json` is for site design only. Live rental listings come from the Flask API after an admin publishes them. If no live homes match an area or filter, the homepage shows a warm empty state.

The public homepage no longer links to Admin. Open `/admin/` directly. The rental application form opens from the homepage CTA instead of sitting expanded on the page. Admins can redesign that form in **Application Form Builder**, then review, PDF-download, or ZIP-export saved applications.

Admin → Site & Contact Settings includes **Gemini API Keys & Quota Fallback**, **Website Theme** (Default or Christmas), and an independent **Holiday Special Rental Offer** banner toggle. Lookups keep using the active Gemini key until it reaches quota, then automatically switch to the next key and stay on it. The Christmas theme restyles the public site and adds gentle snowfall plus festive header, hero, and banner decorations; switching back to Default removes that styling. The holiday banner appears on the homepage and in Saved Houses while it is enabled.

## Backend

See `backend/README.md` for VPS (gunicorn) and PythonAnywhere instructions.

```bash
cd backend
cp .env.example .env
python3 -m pip install -r requirements.txt
python3 app.py
```

Never commit `.env`, the SQLite database, or uploaded photos.
