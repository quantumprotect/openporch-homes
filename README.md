# Openporch Homes

California residential rental listings site with a zero-build HTML/CSS/JS frontend and a portable Flask + SQLite backend.

- Public site: https://quantumprotect.github.io/openporch-homes/
- Admin dashboard: `admin.html`
- API config: `config.js`
- Backend: `backend/`

## Frontend (GitHub Pages)

Serve the repository root. For local development:

```bash
python3 -m http.server 8000
```

On localhost, `config.js` points the site at `http://127.0.0.1:5010`. For production, set `API_BASE` to the deployed API host.

## Backend

See `backend/README.md` for VPS (gunicorn) and PythonAnywhere instructions.

```bash
cd backend
cp .env.example .env
python3 -m pip install -r requirements.txt
python3 app.py
```

Never commit `.env`, the SQLite database, or uploaded photos.
