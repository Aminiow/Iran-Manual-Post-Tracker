# 📮 Iran Post Tracker

**Multi-user, self-hosted Iran Post parcel tracking dashboard with a Persian web UI, a REST API, and an optional automatic CAPTCHA solver.**

A Flask-based tracking platform designed for **Termux / Android**, **Raspberry Pi**, and **small Linux servers**.

![License](https://img.shields.io/badge/License-MIT-yellow.svg)
![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)
![Termux](https://img.shields.io/badge/Termux-ready-green.svg)
![CAPTCHA](https://img.shields.io/badge/CAPTCHA-auto%20%2B%20manual-orange.svg)
![Version](https://img.shields.io/badge/version-2.0.0-blue.svg)

> ⚠️ **Disclaimer:** This project is for personal use and self-hosted deployments. It is not affiliated with, endorsed by, or supported by Iran Post. Use it responsibly and respect the target website's terms of service. Automated CAPTCHA solving is **opt-in behaviour that you control** with the `AUTO_CAPTCHA` environment variable — see [About the CAPTCHA](#-about-the-captcha).

---

## 📖 Table of Contents

- [What's New in v2.0](#-whats-new-in-v20)
- [About the CAPTCHA](#-about-the-captcha)
- [Your Data Stays Local](#-your-data-stays-local)
- [Features](#-features)
- [Authentication & Roles](#-authentication--roles)
- [Security Model](#-security-model)
- [Installation & Quick Start](#-installation--quick-start)
- [Deployment](#-deployment)
- [Configuration](#-configuration)
- [How Tracking & States Work](#-how-tracking--states-work)
- [State Machine](#-state-machine)
- [Routes & Endpoints](#-routes--endpoints)
- [API Authentication](#-api-authentication)
- [Database Schema](#-database-schema)
- [Migration & Upgrading](#-migration--upgrading)
- [Project Structure](#-project-structure)
- [Development](#-development)
- [Troubleshooting](#-troubleshooting)
- [Roadmap](#-roadmap)
- [Contributing](#-contributing)
- [License](#-license)
- [Credits](#-credits)
- [Final Warning](#-final-warning)

---

## 🆕 What's New in v2.0

Version 2.0 is a major release. The tracker moved to Iran Post's current tracking endpoints, added SVG CAPTCHA support with an optional on-device solver, and tightened the live-update behaviour of the dashboard.

| Area | v1.16 (main) | v2.0.0 |
|------|--------------|--------|
| Tracking endpoints | `tracking.post.ir/search.aspx?id=…` (dead) | `tracking.post.ir/New?id=…` + `POST /New` |
| CAPTCHA format | PNG only, always manual | SVG (auto-detected), PNG/JPG/GIF still supported |
| CAPTCHA solving | Manual only | Automatic by default, manual fallback, `AUTO_CAPTCHA=0` forces manual |
| Hourly re-tracking | Always on | Toggle with `HOURLY_DISABLED` |
| Health check | None | `GET /healthz` (no auth) |
| Courier photos | Downloaded in the worker | Unchanged (photo download on delivered / out-for-delivery) |
| Dashboard refresh | Full page reload on terminal state | Server-rendered cards swapped in place via `/api/parcels/<id>/card` |
| Error surfacing | Terminal step only | `last_error` and `terminal_msg` also returned to the UI/API |
| Version | `1.16.0` | `2.0.0` |

**Behaviour changes you should know about:**

- **Old tracking URLs are gone.** The scraper now talks to `/New`; there is no fallback to `search.aspx`. If you were pinned to v1.16 it will stop returning results.
- **Auto-CAPTCHA is on by default.** If you want the original manual-only posture, run with `AUTO_CAPTCHA=0`.
- **Existing databases keep working.** The schema is unchanged (see [Migration & Upgrading](#-migration--upgrading)).

---

## 🤔 About the CAPTCHA

Iran Post protects its tracking search with a CAPTCHA. What the service returns today:

- The CAPTCHA image is delivered as **SVG**, where the four digits live in `<text>` nodes.
- The tracker detects the real image type from the response bytes and `Content-Type` — SVG, PNG, JPG and GIF are all handled.

### Two modes

| Mode | How it works | How to enable |
|------|--------------|---------------|
| **Automatic** (default) | `solve_captcha_svg()` reads the `<text>` nodes of the SVG, skips content inside `<defs>`/`<clipPath>`/`<mask>`/`<symbol>`, and submits the four digits. If the code is rejected or the SVG layout changes, the run falls back to manual entry for that attempt. | `AUTO_CAPTCHA=1` (default) |
| **Manual** | The CAPTCHA image is shown in the web UI with a live countdown (`CAPTCHA_TIMEOUT`). You type the four digits, or POST them to `/api/parcels/<id>/captcha`. | `AUTO_CAPTCHA=0` |

The automatic solver is deliberately **layout-based, not ML-based**: there are no OCR binaries, no model downloads, and no extra dependencies. If Iran Post ships a CAPTCHA that is not SVG, or renders digits as paths instead of `<text>`, the solver returns an empty string and the human fallback takes over.

### ToS note

Iran Post's terms may restrict automated access to its service. The automatic solver can increase the request rate compared with typing CAPTCHAs by hand. If you want a gentler footprint:

```bash
AUTO_CAPTCHA=0 HOURLY_DISABLED=1 python app.py
```

That combination keeps every CAPTCHA manual and disables unattended hourly re-tracking — the tracker only runs when you press a button. This is a factual disclaimer, not legal advice.

---

## 🔒 Your Data Stays Local

- **No telemetry:** No analytics, cloud tracking, or external account service.
- **Local database:** User accounts, parcel records, events, runs, and logs are stored in SQLite.
- **Local files:** CAPTCHA images, solved CAPTCHA copies, courier photos, and debug dumps are stored on your device.
- **Minimal network footprint:** Tracking requests go to `tracking.post.ir`. The interface loads the Vazirmatn font CSS from `cdn.jsdelivr.net`.
- **Password protection:** Passwords are stored as salted PBKDF2-SHA256 hashes, never as plaintext.
- **API key protection:** API keys are stored as SHA-256 hashes. Their plaintext is shown only when generated or rotated.

Keep your database and local storage directories private. User accounts do not encrypt the database or files at rest.

---

## ✨ Features

| Feature | Description |
|---------|-------------|
| Multi-user accounts | Username, password, full name, and email or phone contact information. |
| Role management | Owner, Admin, and User permissions. |
| User isolation | Each user's parcels, events, runs, and logs are scoped to their account. |
| API authentication | Bearer API keys or authenticated session cookies. |
| Hourly automatic tracking | APScheduler runs `hourly_job` on a cron trigger at `minute=0` in Iran time (UTC+03:30). Disable with `HOURLY_DISABLED=1`. |
| Automatic CAPTCHA solving | `solve_captcha_svg()` reads the four digits from the SVG CAPTCHA and retries with manual entry on failure. |
| Manual CAPTCHA fallback | 4-digit CAPTCHA box with a live countdown (`CAPTCHA_TIMEOUT`, default `300s`). |
| Live progress | Stepper and status polling on the dashboard and parcel detail pages; card contents are refreshed from the server without a full reload. |
| Smart pause and state handling | Handles delivery, expiry, CAPTCHA timeout, wrong CAPTCHA, tracking failures, and worker exceptions. |
| Courier details | Captures courier names and downloads courier photos when a parcel is delivered or out for delivery. |
| Delivery history | Day-grouped event history modal for any tracked parcel. |
| Expiry detection | Flags delivered parcels whose delivery timestamp is at least six calendar months old. |
| Admin panel | User management, statistics, logs, and debug tools. |
| Profile management | Update account information and password. |
| API key management | Generate or rotate individual API keys. |
| Logs and diagnostics | Filterable log viewer with search, per-step counts, recent failures, database size, and uptime. |
| Health endpoint | `GET /healthz` returns `{"ok": true, "v": "2.0.0"}` for nginx, systemd, or Termux watchers. |
| In-app API docs | `/docs` renders every endpoint with response samples and copy-paste `curl` commands. |
| Post.ir visual style | Responsive Persian RTL interface using Vazirmatn. |
| Theme support | Auto, light, and dark themes using `post-tracker-theme` in `localStorage`. |
| Local database | SQLite with WAL mode, foreign keys, cascading deletion, and duplicate event prevention. |
| Debug retention | Keeps a limited number of recent HTML/BIN dumps under `debug/`. |
| CAPTCHA retention | Automatically removes old solved CAPTCHA images based on `SOLVED_RETENTION_DAYS`. |

---

## 🔐 Authentication & Roles

The application requires authentication for dashboard and API access.

### Authentication

- **Dashboard:** Session-based login is required for protected routes.
- **API:** Requests can use `Authorization: Bearer <api_key>` or an authenticated session cookie.
- **Registration:** The first registered user becomes the owner. Subsequent users receive the `user` role.
- **Password storage:** Werkzeug PBKDF2-SHA256 with a unique salt.
- **API keys:** Stored as SHA-256 hashes. Plaintext keys are displayed only once when generated or rotated.

### Roles and permissions

| Capability | Owner | Admin | User |
|------------|:-----:|:-----:|:----:|
| View own dashboard | ✓ | ✓ | ✓ |
| Manage own parcels | ✓ | ✓ | ✓ |
| Edit own profile | ✓ | ✓ | ✓ |
| Rotate own API key | ✓ | ✓ | ✓ |
| View all users | ✓ | ✓ | — |
| View all parcels | ✓ | ✓ | — |
| View global logs | ✓ | ✓ | — |
| Filter logs by user | ✓ | ✓ | — |
| View debug dumps | ✓ | ✓ | — |
| Deactivate users | ✓ | ✓ | — |
| Rotate another user's API key | ✓ | ✓ | — |
| Promote users to Admin | ✓ | — | — |
| Demote Admin users | ✓ | — | — |
| Delete users | ✓ | — | — |
| Manage the entire system | ✓ | — | — |

The **owner** has full administrative control. **Admins** can manage users and inspect system-wide information but cannot change user roles or delete accounts. Regular **users** can only manage their own data.

---

## 🛡️ Security Model

| Concern | Protection |
|---------|------------|
| Dashboard access | Session authentication on protected routes. |
| API access | Bearer API key or authenticated session. |
| Parcel isolation | Every user's parcel access is scoped by `user_id`. |
| Admin access | Owner/Admin permission checks for administrative operations. |
| Password storage | Werkzeug PBKDF2-SHA256 password hashing. |
| API key storage | SHA-256 hashes; plaintext shown only once. |
| Session cookies | Signed, `HttpOnly`, `SameSite=Lax` cookies. |
| CAPTCHA retention | Automatic cleanup of solved images after `SOLVED_RETENTION_DAYS`. |
| Debug dumps | Owner/Admin-only access, extension whitelist, and path traversal checks. |
| Debug retention | Limited to the most recent `DEBUG_KEEP_FILES` entries (default 20). |
| Health endpoint | `/healthz` is public, but returns only `ok` and the version string. |
| Network exposure | Defaults to `127.0.0.1`. |
| Process model | Single-process deployment is required for in-memory tracking state. |

> **Important:** Setting `HOST=0.0.0.0` allows network access but does not disable authentication. Do not expose the application directly to the public internet without HTTPS, firewall restrictions, and secure secret management.

---

## 🚀 Installation & Quick Start

### 1. Clone the repository

```bash
git clone https://github.com/Aminiow/Iran-Manual-Post-Tracker.git
cd Iran-Manual-Post-Tracker
```

### 2. Create a virtual environment

```bash
python3 -m venv venv
source venv/bin/activate
```

On Termux, install Python first (`pkg install python`), then activate the environment with the same command.

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

`requirements.txt`:

```txt
Flask>=3.0
requests>=2.31
beautifulsoup4>=4.12
APScheduler>=3.10
```

### 4. Start the application

```bash
python app.py
```

You should see something like:

```text
Iran-Post-Tracker v2.0.0 : http://127.0.0.1:5000  |  db=./tracker.db  |  auto-captcha=ON
```

Open the dashboard:

http://127.0.0.1:5000

Check the service is healthy (no login needed):

```bash
curl http://127.0.0.1:5000/healthz
# {"ok": true, "v": "2.0.0"}
```

### 5. Create your account

1. Open the registration page.
2. Choose a username (3–32 characters, `a-z`, `0-9`, `_`), a password (8+ characters), your full name, and an email or phone number.
3. Register your account.

- The first registered user automatically becomes the **Owner**.
- Subsequent registrations create regular **User** accounts.

> ⚠️ **Process note:** `bootstrap()` starts the `BackgroundScheduler`. Tracking state (`RUNS`, `ACTIVE`, CAPTCHA events/codes, run owners) lives in process memory. Run the application as a single process. Do not use multiple worker processes with Gunicorn or similar servers unless the architecture is changed to support shared state and a separate scheduler.

---

## 📱 Deployment

### Termux — Bash alias

Add the following alias to `~/.bashrc`:

```bash
alias post-tracker='cd ~/Iran-Manual-Post-Tracker && source venv/bin/activate && python app.py'
```

Reload your shell configuration:

```bash
source ~/.bashrc
```

Start the tracker:

```bash
post-tracker
```

### Linux — systemd service

Create `/etc/systemd/system/post-tracker.service`:

```ini
[Unit]
Description=Iran Post Tracker
After=network-online.target

[Service]
WorkingDirectory=/opt/Iran-Manual-Post-Tracker
Environment=HOST=127.0.0.1
Environment=PORT=5000
Environment=SECRET_KEY=replace-with-a-long-random-string
Environment=AUTO_CAPTCHA=1
ExecStart=/opt/Iran-Manual-Post-Tracker/venv/bin/python app.py
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

Enable and start the service:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now post-tracker
```

View logs:

```bash
sudo journalctl -u post-tracker -f
```

### Reverse proxy — nginx health check

Because `/healthz` needs no authentication, it is safe to wire into an uptime monitor:

```nginx
location = /healthz {
    proxy_pass http://127.0.0.1:5000/healthz;
    access_log off;
}
```

---

## ⚙️ Configuration

Configure the application through environment variables. Defaults are shown in `app.py`'s module header.

| Variable | Default | Description |
|----------|---------|-------------|
| `HOST` | `127.0.0.1` | Flask bind address. |
| `PORT` | `5000` | Flask listening port. |
| `DB_PATH` | `<script_dir>/tracker.db` | SQLite database location. |
| `SECRET_KEY` | random per boot | Flask session signing key. Set it explicitly so sessions survive restarts. |
| `CAPTCHA_DIR` | `<script_dir>/captchas` | Temporary CAPTCHA image directory. |
| `SOLVED_DIR` | `<CAPTCHA_DIR>/solved` | Accepted CAPTCHA image directory. |
| `COURIER_DIR` | `<script_dir>/couriers` | Downloaded courier photos. |
| `DEBUG_DIR` | `<script_dir>/debug` | HTML/BIN failure dump directory. |
| `CAPTCHA_TIMEOUT` | `300` | Seconds the manual CAPTCHA box waits before timing out. |
| `SOLVED_RETENTION_DAYS` | `7` | Retention period for solved CAPTCHA images. |
| `DEBUG_KEEP_FILES` | `20` | Number of newest debug dumps to keep. |
| `AUTO_CAPTCHA` | `1` | `1` = solve the SVG CAPTCHA automatically, `0` = always require manual entry. |
| `HOURLY_DISABLED` | `0` | `1` = do not start the hourly re-tracking cron. |

The default bind address is intentionally restricted to localhost.

---

## 🧠 How Tracking & States Work

### Tracking number validation

Tracking numbers are validated against:

```regex
^\d{13,24}$
```

Only numbers containing 13–24 digits are accepted. Duplicate tracking numbers are rejected with `409 Conflict`.

### User-scoped tracking

Each parcel belongs to a user through its `user_id`.

- Regular users can access only their own parcels.
- Admins and Owners can inspect system-wide parcel information.
- API responses are restricted according to the authenticated user's permissions.
- Events, runs, and tracking operations are reached through parcel ownership checks.

### The tracking flow

1. `GET https://tracking.post.ir/New?id=<number>` is fetched with a mobile browser `User-Agent`.
2. If the page already contains results (`#listView` or `#trackingResults`), events are parsed immediately.
3. Otherwise the SVG CAPTCHA and the search form (`#searchForm`) are extracted.
4. **Automatic mode:** the digits are read from the SVG and submitted to `POST /New`.
5. **Manual mode (or auto failure):** the image is served to the browser and the run waits up to `CAPTCHA_TIMEOUT` seconds for a 4-digit code.
6. Results are parsed into events, written to SQLite, and the parcel's status is updated.

### Delivered and inferred states

Only `delivered` and `out_for_delivery` come from parsed tracking events (`DONE_PAT` / `OUT_PAT`, normalised Persian text with `ي→ی`, `ك→ک` and zero-width space handling).

Other terminal conditions — expiry, CAPTCHA timeout, wrong CAPTCHA, tracking failure, worker exceptions — are inferred from emitted tracking steps.

### Out-for-delivery behavior

When the newest tracking event matches `OUT_PAT` and the parcel is not delivered:

- Courier information is updated.
- A courier card is displayed.
- The parcel stays active, and hourly tracking continues.

### CAPTCHA submission

`POST /api/parcels/<int:pid>/captcha` requires a four-digit code.

- `400` — invalid CAPTCHA format.
- `409` — no active tracking run, or no run currently waiting for a CAPTCHA.
- A successful submission resumes the waiting tracking operation.

### Database integrity

The application uses:

- SQLite WAL mode and `busy_timeout=30000`.
- Foreign key enforcement.
- Cascading deletion for related records.
- Schema checks and migrations through `init_db()`.
- Duplicate event prevention.

---

## 🔄 State Machine

| Terminal step | Stored `paused_reason` | Dashboard behavior |
|---------------|------------------------|--------------------|
| `delivered` | `delivered` | Delivery card, history popup, expiry tag when applicable. |
| `expired` | `expired` | Muted expired badge; tracked again only after a manual reset. |
| `out_for_delivery` | `NULL` (`paused=0`, stays active) | Courier card; hourly checks continue. |
| `captcha_wrong` | the error message emitted by the run | Warning badge; **Track now** re-enabled. |
| `timeout` | the error message emitted by the run | Warning badge; **Track now** re-enabled. |
| `error` | the error message emitted by the run | Warning badge; **Track now** re-enabled. |

`paused_reason` is also the value surfaced as `last_error` in the API and in the UI, so the terminal failure message is visible without opening the admin log.

---

## 🌐 Routes & Endpoints

There is also a full in-app reference at **`/docs`**, rendered from the same data the API uses — including response samples and a ready-to-run `curl` for every endpoint.

### Authentication routes

| Route | Method | Description |
|-------|--------|-------------|
| `/register` | GET / POST | Register a new account. First user becomes Owner. |
| `/login` | GET / POST | Authenticate and create a session. |
| `/logout` | POST | End the current session. |
| `/api/username-available?u=alice` | GET | Check username availability (no auth). |
| `/account` | GET / POST | Edit profile information and password. |
| `/account/api-key` | POST | Generate or rotate the current user's API key. |

### Admin and Owner routes

| Route | Method | Description |
|-------|--------|-------------|
| `/admin` | GET | Administrative dashboard and statistics. |
| `/admin/users` | GET | Search and view registered users. |
| `/admin/users/<int:uid>` | GET / POST | View or edit a user. Owner can manage roles and delete users. |
| `/admin/users/<int:uid>/api-key` | POST | Rotate another user's API key. |
| `/admin/users/<int:uid>/delete` | POST | Delete a user and their data (Owner only). |
| `/admin/logs` | GET | Global log viewer with filters. |
| `/admin/debug` | GET | List and inspect debug dumps (`.html`, `.bin`, `.svg`, `.png`, …). |

### Web routes

| Route | Method | Description |
|-------|--------|-------------|
| `/` | GET | User dashboard with their parcels and tracking information. |
| `/parcel/<int:pid>` | GET | Parcel detail page with live progress and history. |
| `/parcel/<int:pid>/delete` | POST | Delete a parcel and its associated records. |
| `/docs` | GET | In-app API documentation. |
| `/healthz` | GET | Health check, no auth: `{"ok": true, "v": "2.0.0"}`. |
| `/captchas/<path:name>` | GET | Serve CAPTCHA images (SVG/PNG/JPG/GIF), `Cache-Control: no-store`. |
| `/couriers/<path:name>` | GET | Serve courier photos. |
| `/debug/<path:name>` | GET | Serve restricted debug dumps (admins only). |

### JSON API

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/api/parcels` | List parcels accessible to the authenticated user. |
| POST | `/api/parcels` | Create a parcel and start tracking. |
| GET | `/api/parcels/<int:pid>` | Get a parcel, its events, and recent runs. |
| GET | `/api/parcels/<int:pid>/card` | Server-rendered HTML card for one parcel (used for in-place refreshes). |
| GET | `/api/parcels/<int:pid>/delivery` | Day-grouped events and courier metadata. Works for undelivered parcels too (`delivered: false`). |
| DELETE | `/api/parcels/<int:pid>` | Delete a parcel and associated records. |
| POST | `/api/parcels/<int:pid>/track` | Start tracking (409 if delivered, expired, or already running). |
| POST | `/api/parcels/<int:pid>/captcha` | Submit a CAPTCHA for a waiting tracking run. |
| GET | `/api/status/<int:pid>` | Live steps, terminal reason, and CAPTCHA metadata for one parcel. |
| GET | `/api/active_status` | Summaries of every run the caller can see. |

Route availability and exact response codes are kept in sync with `app.py`; when in doubt, `/docs` is generated from the same `DOCS` table the README mirrors.

---

## 🔑 API Authentication

API requests support Bearer token authentication.

### 1. Generate an API key

1. Log in to your account.
2. Open `/account`.
3. Choose **🔄 Generate new key**.
4. Copy and securely save the generated key.

> **Important:** The plaintext API key is displayed only once. If you lose it, rotate it — the old key is invalidated immediately.

### 2. Use your API key

List your parcels:

```bash
curl -H "Authorization: Bearer ipt_xxx..." \
  http://127.0.0.1:5000/api/parcels
```

**Add a parcel** (tracking starts immediately):

```bash
curl -X POST http://127.0.0.1:5000/api/parcels \
  -H "Authorization: Bearer ipt_xxx..." \
  -H "Content-Type: application/json" \
  -d '{"tracking_number":"123456789012345","label":"My Parcel"}'
```

**Watch the run** until `done: true`:

```bash
curl -H "Authorization: Bearer ipt_xxx..." \
  http://127.0.0.1:5000/api/status/16
```

**Submit a CAPTCHA** — only needed when `latest_step` is `waiting_captcha` (i.e. auto-solve was disabled or rejected):

```bash
curl -X POST http://127.0.0.1:5000/api/parcels/16/captcha \
  -H "Authorization: Bearer ipt_xxx..." \
  -H "Content-Type: application/json" \
  -d '{"code":"1234"}'
```

**Read the result:**

```bash
curl -H "Authorization: Bearer ipt_xxx..." \
  http://127.0.0.1:5000/api/parcels/16
```

### Errors

Errors always look like `{"ok": false, "error": "پیام"}` and use `400` / `401` / `404` / `409`.

### API key security

- Never share your API key.
- Do not commit API keys to Git.
- Do not include API keys in screenshots or public logs.
- Rotate your key immediately if it is exposed.
- Use HTTPS when accessing the application over an untrusted network.

---

## 🗄️ Database Schema

The application uses SQLite with WAL mode. The schema is unchanged from v1.16.

### Users

```sql
users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL,
  full_name TEXT NOT NULL,
  contact TEXT NOT NULL,
  password_hash TEXT NOT NULL,
  api_key_hash TEXT UNIQUE,
  role TEXT NOT NULL DEFAULT 'user',
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL,
  last_login TEXT,
  api_key_created_at TEXT
)
```

### Parcels

```sql
parcels(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  tracking_number TEXT NOT NULL,
  label TEXT,
  created_at TEXT NOT NULL,
  last_checked TEXT,
  last_success TEXT,
  last_error TEXT,
  paused INTEGER NOT NULL DEFAULT 0,
  paused_reason TEXT,
  delivered INTEGER NOT NULL DEFAULT 0,
  delivered_at TEXT,
  courier_name TEXT,
  courier_img TEXT,
  UNIQUE(user_id, tracking_number)
)
```

### Events

```sql
events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  parcel_id INTEGER NOT NULL REFERENCES parcels(id) ON DELETE CASCADE,
  date_str TEXT,
  time_str TEXT,
  seq TEXT,
  description TEXT,
  location TEXT,
  first_seen TEXT NOT NULL,
  UNIQUE(parcel_id, date_str, time_str, description)
)
```

### Runs

```sql
runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  parcel_id INTEGER NOT NULL REFERENCES parcels(id) ON DELETE CASCADE,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  success INTEGER NOT NULL DEFAULT 0,
  error TEXT,
  new_events INTEGER NOT NULL DEFAULT 0
)
```

### Logs

```sql
logs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
  parcel_id INTEGER,
  timestamp TEXT NOT NULL,
  step TEXT NOT NULL,
  message TEXT NOT NULL
)
```

### Database features

- SQLite WAL mode for concurrent read/write behaviour.
- User-to-parcel ownership relationships.
- Cascading deletion of related parcel records.
- Persistent tracking history and per-run counters.
- Unique username and API key hash constraints.
- Password hashes instead of plaintext passwords.
- Duplicate event prevention via a unique key on `(parcel_id, date_str, time_str, description)`.

---

## 🔄 Migration & Upgrading

### From v1.16 (current `main`) to v2.0.0

1. Back up your database:

   ```bash
   cp tracker.db tracker.db.backup
   ```

2. Replace `app.py` with the v2.0.0 file.
3. Start the application. `init_db()` runs as before and the schema is unchanged, so no SQL changes are required.
4. Visit `/healthz` and confirm the version is `2.0.0`.
5. Push a test tracking run from the dashboard.

What changes for you:

- **Tracking URLs are new.** Anything that relied on `search.aspx` (bookmarks, scraping scrapes, older forks) is stale.
- **Auto-CAPTCHA is on.** Set `AUTO_CAPTCHA=0` to return to manual-only.
- **`.svg` CAPTCHAs now work** end to end — they are saved, solved, and moved into `captchas/solved/` with the `.svg` suffix preserved.

### From pre-1.16 databases

Version 1.16 introduced user accounts and per-user data isolation. `init_db()` adds the required `user_id` columns, but existing parcels and logs must be assigned to an account.

1. Back up your database.
2. Start v2.0.0.
3. Register your first account (it becomes the Owner).
4. Stop the application.
5. Assign existing rows to the Owner (assuming the Owner has `id = 1`):

   ```sql
   UPDATE parcels SET user_id = 1 WHERE user_id IS NULL;
   UPDATE logs    SET user_id = 1 WHERE user_id IS NULL;
   ```

6. Restart the application.

> ⚠️ **Migration warning:** Adding a `user_id` column does not assign existing records automatically. Verify ownership in the database before relying on an old dataset.

---

## 📁 Project Structure

```text
Iran-Manual-Post-Tracker/
├── app.py                  # the whole application (v2.0.0)
├── requirements.txt
├── README.md
├── CHANGELOG.md
├── LICENSE
├── .gitignore
│
├── tracker.db              # created automatically (WAL + -shm/-wal files)
├── captchas/
│   └── solved/             # accepted CAPTCHAs, pruned after SOLVED_RETENTION_DAYS
├── couriers/               # downloaded courier photos
└── debug/                  # HTML/BIN failure dumps (newest DEBUG_KEEP_FILES kept)
```

The implementation is intentionally kept in a single `app.py` to simplify deployment on Termux and resource-constrained devices.

HTML templates are embedded in Python and loaded through Jinja's `DictLoader`. Separate `templates/` and `static/` directories are not required.

`.gitignore` keeps ignoring: `tracker.db*`, `captchas/`, `couriers/`, `debug/`, `__pycache__/`, `*.bak*`, `*.working*`.

---

## 🛠️ Development

Run the application:

```bash
python app.py
```

Run with the manual CAPTCHA only and no hourly cron:

```bash
AUTO_CAPTCHA=0 HOURLY_DISABLED=1 python app.py
```

### Scheduler notes

- The built-in scheduler starts inside `bootstrap()` and is skipped entirely when `HOURLY_DISABLED=1`.
- The scheduler and tracking state are process-local.
- Multiple application worker processes are not supported by the current architecture.
- External WSGI runners that skip `bootstrap()` will not start the scheduler.

### Useful database commands

Inspect recent logs:

```bash
sqlite3 tracker.db "SELECT timestamp, step, message FROM logs ORDER BY id DESC LIMIT 20;"
```

Manually reactivate a parcel:

```bash
sqlite3 tracker.db "UPDATE parcels SET paused=0, paused_reason=NULL WHERE id=1;"
```

Inspect registered users:

```bash
sqlite3 tracker.db "SELECT id, username, role, active FROM users;"
```

Vacuum the database:

```bash
sqlite3 tracker.db "VACUUM;"
```

---

## 🐛 Troubleshooting

### Automatic CAPTCHA solving does not work

- Confirm the CAPTCHA is SVG. The solver only understands `<text>` nodes.
- Check the run's debug `/admin/debug` dumps — if the page shows a different CAPTCHA format, the run falls back to manual entry.
- Set `AUTO_CAPTCHA=0` if you'd rather type the digits yourself.

### Registration is unavailable

- Check whether the application is running.
- Verify that the database is writable.
- Check whether the username is already registered.
- Inspect the application logs for database errors.

### API returns Unauthorized

- Verify that the API key is correct.
- Make sure the `Authorization` header uses the `Bearer` format.
- Generate a new API key if the previous one was lost or rotated.
- Confirm that your account is active.

### A user cannot access a parcel

- Verify that the parcel belongs to the authenticated user.
- Check its `user_id` in the database.
- Admins and Owners have broader access according to their permissions.

### Hourly tracking does not run

- Check `HOURLY_DISABLED` — set to `1` it will not run at all.
- Start the application using `python app.py` so `bootstrap()` runs.
- Do not run multiple application processes with independent scheduler instances.

### CAPTCHA timed out

- The default `CAPTCHA_TIMEOUT` is 300 seconds.
- When the timer expires the run records a timeout and pauses the parcel.
- Trigger tracking again to request a new CAPTCHA.

### Tracking fails or the layout looks wrong

- Check `/admin/debug` for a retained HTML dump of the response.
- If Iran Post's site structure changes, review `parse_results()`, `build_form()`, and `server_error()`.
- The scraper targets `/New`; older `search.aspx` endpoints are no longer used and will not be retried.

### CAPTCHA image is blank or too small

- Iran Post may temporarily rate-limit requests.
- Wait about a minute and request a fresh CAPTCHA.
- Check the application logs for HTTP or image-processing errors.

### SQLite database locked

- Confirm `busy_timeout=30000` is in effect (it is set on every connection).
- Reduce concurrent database operations.
- Keep the single-process deployment model.

### Application is slow over LAN

- Iran Post response times depend on your network and ISP restrictions.
- Check the configured request timeout (`TIMEOUT`, 12s connect / 25s read).
- Verify that the host device has a stable connection.

---

## 🗺️ Roadmap

- [ ] Optional HTTP Basic Authentication for reverse-proxy deployments
- [ ] Telegram delivery notifications
- [ ] ntfy push notifications
- [ ] Export tracking events to CSV and JSON
- [ ] Pluggable notification interface
- [ ] Optional OCR fallback for non-SVG CAPTCHAs (opt-in, disabled by default)
- [ ] Multi-language interface (currently Persian-only)
- [ ] Automated tests for authentication and authorization
- [ ] Database backup and restore interface
- [ ] Account recovery workflow
- [ ] Improved audit logging for administrative actions

---

## 🤝 Contributing

Contributions, bug reports, and pull requests are welcome.

Please follow these guidelines:

1. Keep the implementation inside `app.py` unless refactoring is genuinely necessary.
2. Preserve user data isolation.
3. Do not weaken authentication or role checks.
4. Test Owner, Admin, and User permissions separately.
5. Test both light and dark themes.
6. Test the interface on mobile devices, especially Android and Termux.
7. If you touch the CAPTCHA path, verify **both** `AUTO_CAPTCHA=1` and `AUTO_CAPTCHA=0`, and keep the manual fallback intact.
8. Update the README and `CHANGELOG.md` whenever behaviour changes.
9. Never commit databases, credentials, API keys, or personal tracking information.

---

## 📜 License

This project is licensed under the MIT License.

See the `LICENSE` file for details.

---

## 🙏 Credits

- **Iran Post** — tracking data source (`tracking.post.ir`)
- **Vazirmatn** — Persian typeface by @rastikerdar
- **Flask** — web application framework
- **Werkzeug** — password hashing and security utilities
- **APScheduler** — background scheduling
- **BeautifulSoup4** — HTML/SVG parsing
- **Requests** — HTTP communication

Built with ❤️ using Python and Termux.

---

## ⚠️ Final Warning

Iran-Post-Tracker interacts with a public website and stores account and parcel information locally.

- Tracking information may be sensitive. Only track parcels you are authorized to access.
- Keep your database and backup files private.
- Never share your passwords or API keys.
- Avoid exposing the dashboard to the public internet without HTTPS, firewall, and deployment protections.
- Admin and Owner accounts have access to sensitive system-wide information. Protect their credentials carefully.
- Iran Post may change its website structure at any time, which can break scraping or the CAPTCHA solver.
- Automatic CAPTCHA solving is a configurable convenience, not a guarantee. Set `AUTO_CAPTCHA=0` if you prefer manual verification.

---

Thank you for using **Iran Post Tracker**! 📮
