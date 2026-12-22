# Changelog

All notable changes to this project are documented here. Versions follow [Semantic Versioning](https://semver.org/).

## 2.0.0

### Changed
- Migrated the scraper to Iran Post's current endpoints: `tracking.post.ir/New?id=…` for the page and `POST /New` for the search form. The old `search.aspx` URLs are no longer used.
- CAPTCHA images are now detected by their real type (SVG, PNG, JPG, GIF) from the response bytes and `Content-Type`, instead of assuming PNG.
- Dashboard cards are refreshed from the server (`/api/parcels/<id>/card`) and swapped in place, so the home and detail pages no longer reload on every terminal state.
- `last_error` and `terminal_msg` are returned by `/api/status/<id>` and `/api/active_status`, and shown in failure banners.
- Rewrote the README for v2.0: CAPTCHA section, configuration table, routes, state machine, and migration notes.

### Added
- Automatic SVG CAPTCHA solving (`solve_captcha_svg()`), enabled by default.
- `AUTO_CAPTCHA` env var (`1` default): set to `0` to force manual CAPTCHA entry.
- `HOURLY_DISABLED` env var (`0` default): set to `1` to skip the hourly re-tracking cron.
- `GET /healthz` — unauthenticated health check returning `{"ok": true, "v": VERSION}`.
- `GET /api/parcels/<id>/card` — server-rendered card HTML for in-place UI refresh.
- In-app API documentation at `/docs`.
- Admin debug view now lists `.bin` and `.svg` dumps alongside `.html`.

### Fixed
- `bootstrap()` now cleans stale CAPTCHA files of every extension (`captcha_*`), not just `captcha_*.png`.
- `emit()`/terminal-state bookkeeping in `run_tracking()`'s `finally` block: `terminal` is set before `cleanup()` starts, so a finished run is never reported as still running.
- Removed the duplicate `_submit_captcha_code` definition.
- `finalize()` is now passed the raw response HTML (`post.text`) instead of `str(BeautifulSoup)`, which dropped the `<!doctype>`/`<html>` wrappers.
- `solve_captcha_svg()` no longer re-imports `BeautifulSoup`.
- `api_active_status` guards against an empty ID set before querying `last_error`.
- `is_delivery_expired()` parses the ISO timestamp once.
- `settle()` keeps the correct extension for `.svg` CAPTCHAs.
- Detail-page polling refreshes card badges after a successful run; `bindCard()` re-binds handlers inside swapped cards, including `.hero.click`.
- `api_track` clears `paused` and `paused_reason` in a single `UPDATE`.

## 1.16.0

### Added
- User accounts with registration and login.
- Owner / Admin / User roles.
- Per-user parcel, event, run, and log isolation.
- Per-user hashed API keys with rotation.
- Admin panel, global log viewer, and restricted debug dumps.
- Profile editing and password changes.
- User-to-parcel isolation in every API response.

## 1.15.0

### Fixed
- Escaped server messages in the live log (XSS).
- CAPTCHA countdown no longer restarts on page reload.
- Debug dump cleanup keeps the newest 20 files.
- Version number matches the README.

### Added
- Docstrings, `.gitignore`, `LICENSE`, `requirements.txt`.
