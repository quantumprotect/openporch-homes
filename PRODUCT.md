# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

Zero-build HTML/CSS/JS frontend at the repository root for GitHub Pages, plus a Python Flask + SQLite backend in `backend/` using `flask`, `flask-cors`, and `reportlab` for application PDF export besides the Python standard library.

## Users

Florida and California renters browsing residential listings, saving favorites, applying, and chatting with an agent. The site operator (admin) looks up addresses with Gemini, reviews pending houses, publishes inventory, handles applications, replies in chat, and edits public contact copy.

## Product Purpose

Openporch Homes is a Florida and California residential rental listings site. Renters can search public homes, inspect details, apply, and message an agent. The admin keeps unpublished Gemini lookups off the public site until review. Success is a complete, deployable listings workflow: GitHub Pages frontend, portable Flask backend, and no committed secrets.

## Positioning

Listings enter through Gemini address lookup. Florida lookups take property details, photos, and 3D tour links from the matching amh.com listing, with Zillow, Redfin, Rent.com, and similar sites used only for rent price comparison. California lookups keep the previous Zillow / Redfin / Rent.com listing prompt. Lookups land in pending review and only become public after an admin decision. Contact details and brand copy are live-editable from the admin dashboard. The public site never names or compares against AMH.

## Operating Context

Frontend is intended for GitHub Pages from `main` `/`. Backend is intended for Oluchi's VPS (`https://realty-api.axionswap.com`) and is portable to PythonAnywhere. Local development uses `http://127.0.0.1:5010`. Gemini lookup requires `GEMINI_API_KEY` or keys saved in Admin. Optional `GEMINI_API_KEYS` seeds extra fallback keys. Admin login uses `ADMIN_PASSWORD`.

## Capabilities and Constraints

Public: search and filter public houses, Florida and California state and area filters, favorites in `localStorage`, property detail with gallery and virtual tour, Compare Rent on listing cards and house details, tap-to-reveal phone number, renter sign-in/register with email or Openporch Protect captcha, rental application opened from a homepage CTA and rendered from the saved admin form schema (no SSN, government ID, or payment data), applicant-to-agent chat with 3s polling, live site settings, optional rotating top-viewed showcase, admin-selected Default or Christmas website theme, and an optional Holiday Special Rental Offer banner on the homepage and Saved Houses.

Admin: token auth, Gemini API key manager with sticky quota fallback, single and batch Gemini lookup with automatic photo download, Florida and California rental `.txt` prompt generation, `.txt` report paste/upload and JSON import for one or many houses, Incoming Push Requests from AI webhooks, public paste URLs, or 1-click prompt links with Accept/Reject before Review, duplicate address checks against the House List and Review List, pending review with bulk approve, inventory list/delist/edit/delete with bulk publish and view counts, other-site rent comparison editing, applications with PDF and ZIP export, application form builder, registered renters, chat inbox, site settings, Discord alerts, signup verification mode, homepage showcase mode, website theme, holiday offer banner, auto price review for newly added official rents, and admin password change.

House status is `pending`, `delisted`, or `public`. Public API returns only `public` houses.

Do not invent a DRE license number or live listing inventory. Design photography may show homes and Florida or California neighborhoods, but it must not be presented as available rental listings. Default office copy is Carmel-by-the-Sea, CA 93921 (Online Leasing Office — By Appointment) and the default contact phone is (442) 439-3098. Both remain editable in Admin → Site Settings.

## Brand Commitments

Name: Openporch Homes (`openporchhomes.com`, default contact `hello@openporchhomes.com`). Florida and California residential rentals. Visual system: warm cream and linen surfaces, terracotta actions, amber and coastal teal accents, Source Sans 3, and a calm uncluttered layout. Custom logo: welcoming open-porch house mark.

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
