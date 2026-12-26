# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

Zero-build HTML/CSS/JS frontend at the repository root for GitHub Pages, plus a Python Flask + SQLite backend in `backend/` using only `flask` and `flask-cors` besides the Python standard library. Confirmed by the build request.

## Users

California renters browsing residential listings, saving favorites, applying, and chatting with an agent. The site operator (admin) looks up addresses with Gemini, reviews pending houses, publishes inventory, handles applications, replies in chat, and edits public contact copy.

## Product Purpose

Openporch Homes is a California residential rental listings site. Renters can search public homes, inspect details, apply, and message an agent. The admin keeps unpublished Gemini lookups off the public site until review. Success is a complete, deployable listings workflow: GitHub Pages frontend, portable Flask backend, and no committed secrets.

## Positioning

Listings enter through Gemini address lookup (Zillow and public listing search), land in pending review, and only become public after an admin decision. Contact details and brand copy are live-editable from the admin dashboard.

## Operating Context

Frontend is intended for GitHub Pages from `main` `/`. Backend is intended for Oluchi's VPS (`https://realty-api.axionswap.com`) and is portable to PythonAnywhere. Local development uses `http://127.0.0.1:5010`. Gemini lookup requires `GEMINI_API_KEY`. Admin login uses `ADMIN_PASSWORD`.

## Capabilities and Constraints

Public: search and filter public houses, favorites in `localStorage`, property detail with gallery and virtual tour, tap-to-reveal phone number, renter sign-in/register with email or Openporch Protect captcha, rental application (no SSN, government ID, or payment data), applicant-to-agent chat with 3s polling, live site settings.

Admin: token auth, single and batch Gemini lookup with automatic photo download, pending review, inventory list/delist/edit/delete, applications, registered renters, chat inbox, site settings, Discord alerts, signup verification mode, and admin password change.

House status is `pending`, `delisted`, or `public`. Public API returns only `public` houses.

Do not invent a DRE license number or live listing inventory. Default office copy is Carmel-by-the-Sea, CA 93921 (Online Leasing Office — By Appointment) and the default contact phone is (442) 439-3098. Both remain editable in Admin → Site Settings.

## Brand Commitments

Name: Openporch Homes (`openporchhomes.com`, default contact `hello@openporchhomes.com`). California-focused residential rentals. Visual system pinned by the request: Norhart minimalist neutrals, Source Sans 3, Pacific Blue `#1D5BD6`, coral `#D92D20` for saved hearts and New badges, emerald `#067647` for Available. Custom logo: welcoming open-porch house mark.

## Evidence on Hand

No real listing photos, testimonials, license numbers, or office photography were provided. Demo or empty states must not present fabricated commercial claims as fact.

## Product Principles

- Unpublished houses stay off the public site until an admin reviews them.
- Renters should be able to search, apply, and chat without friction.
- Secrets stay in environment variables; the repo stays portable.
- Every listing field remains editable after lookup.
- Public brand and contact copy come from saved settings.

## Accessibility & Inclusion

Mobile-first layout, keyboard-reachable controls, visible focus, and `prefers-reduced-motion` respected. No product-specific WCAG audit was requested beyond clean, usable forms and touch targets.
