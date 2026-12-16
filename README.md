# 📮 Manual-Iran-Post-Tracker

Manual-CAPTCHA, self-hosted Iran Post parcel tracking dashboard.

Runs comfortably on Termux / Android, a Raspberry Pi, or any small Linux box.

![License](https://img.shields.io/badge/License-MIT-yellow.svg)
![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)
![Termux](https://img.shields.io/badge/Termux-ready-green.svg)
![CAPTCHA](https://img.shields.io/badge/CAPTCHA-manual-orange.svg)
![Version](https://img.shields.io/badge/version-1.15.0-blue.svg)

> ⚠️ **Disclaimer:** This project is for personal use only. It is not affiliated with, endorsed by, or supported by Iran Post. Use responsibly and respect the target site's terms of service. CAPTCHA solving is intentionally manual (no OCR bypass) — it's the core design, not a limitation.

---

## 📖 Table of Contents

- [Why Manual CAPTCHA?](#-why-manual-captcha)
- [Your Data Stays Local](#-your-data-stays-local)
- [Features](#-features)
- [Installation & Quick Start](#-installation--quick-start)
- [Deployment Shortcuts](#-deployment-shortcuts)
- [Configuration](#️-configuration)
- [How Tracking & States Work](#-how-tracking--states-work)
- [Routes & Endpoints](#-routes--endpoints)
- [Database Schema](#️-database-schema)
- [Project Structure](#-project-structure)
- [Development](#️-development)
- [Troubleshooting](#-troubleshooting)
- [Roadmap](#️-roadmap)
- [Contributing](#-contributing)
- [License](#-license)
- [Credits](#-credits)

---

## 🤔 Why Manual CAPTCHA?

Automated CAPTCHA solving is intentionally out of scope because:

- It violates the target site's terms of service.
- It avoids putting unnecessary automated load on Iran Post's infrastructure.
- Manual entry keeps the codebase simple, honest, and easy to self-host without heavy ML dependencies.
- You only solve a puzzle when one is required — a few seconds of work, once per parcel, once an hour at most.

If you need a fully automated solution, this project is not for you. That is by design.

---

## 🔒 Your Data Stays Local

- **Zero telemetry** — no cloud services, no analytics, no third-party tracking.
- **Local storage** — `tracker.db` (plus solved CAPTCHA images in `captchas/solved/`, courier photos in `couriers/`, and debug dumps in `debug/`) lives locally on your device. Back it up and keep it private.
- **Minimal network footprint** — the only outbound traffic goes to `tracking.post.ir` (plus the Vazirmatn font CSS from `cdn.jsdelivr.net` in the base HTML template).

---

## ✨ Features

| Feature | Description |
|---|---|
| Hourly automatic tracking | `BackgroundScheduler` runs `hourly_job` on a cron trigger (`minute=0`, `IRAN_TZ = UTC+03:30`) for every non-paused, non-expired, non-delivered parcel. |
| Manual CAPTCHA solving | Displays the 4-digit CAPTCHA image in the browser with a live countdown (`CAPTCHA_TIMEOUT`, default `300s`). |
| Smart pause & state handling | Pauses on delivered, expired, captcha timeout, wrong captcha, tracking failed, or worker exception. `out_for_delivery` shows a courier card without pausing. |
| Courier details | Captures courier name and downloads the courier photo to `couriers/` when a parcel is delivered or out for delivery. |
| 6-month expiry badge | Flags delivered parcels whose delivery timestamp is ≥ 6 calendar months old (`is_delivery_expired()`), and recognises 6-month / 1002 expiry responses during tracking. |
| Delivery popup | Day-grouped event history modal on the dashboard for delivered parcels. |
| Rich logs & diagnostics | `/logs` provides step filters, text search, counts, recent failures, DB size, uptime, and clickable `[debug/xxx.html]` links. |
| Post.ir visual style | Responsive RTL UI in Vazirmatn with auto / light / dark theme toggle (`post-tracker-theme` in `localStorage`). |
| Live progress tracking | Stepper bar and live status polling on both the dashboard and `/parcel/`. |
| Local database | SQLite with WAL mode, `ON DELETE CASCADE`, and deduplication on `(parcel_id, seq, time_str)`. No external DB or cloud service required. |
| Debug dumps | HTML dumps of failed scrapes written to `debug/` — last 20 `.html` files retained. |

---

## 🚀 Installation & Quick Start

### 1. Clone & Set Up Environment

```bash
git clone https://github.com/you/Manual-Iran-Post-Tracker.git
cd Manual-Iran-Post-Tracker

python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

**requirements.txt:**

```txt
flask>=3.0
requests>=2.31
beautifulsoup4>=4.12
apscheduler>=3.10
```

### 2. Create a License File

```bash
curl -o LICENSE https://raw.githubusercontent.com/licenses/license-templates/master/templates/mit.txt
```

### 3. Run the Dashboard

```bash
python app.py
```

Open [http://127.0.0.1:5000](http://127.0.0.1:5000) in your browser.

> 📌 **Important process note:** The `BackgroundScheduler` only starts inside `bootstrap()` when running `python app.py`. In addition, `STATE_LOCK`, `RUNS`, `ACTIVE`, `CAPTCHA_EVENTS`, and `CAPTCHA_CODES` live in process memory — run as a single-process server (use `use_reloader=False`), not across multiple worker processes.

---

## 📱 Deployment Shortcuts

### Termux — ~/.bashrc alias

Termux sessions restart often; add a shortcut to launch the tracker quickly:

```bash
# ~/.bashrc
alias post-tracker='cd ~/post-tracker && source venv/bin/activate && python app.py'
```

### Linux — systemd service

To run the tracker as a background service on Linux, create `/etc/systemd/system/post-tracker.service`:

```ini
[Unit]
Description=Manual-Iran-Post-Tracker
After=network-online.target

[Service]
WorkingDirectory=/opt/post-tracker
Environment=HOST=127.0.0.1
Environment=PORT=5000
ExecStart=/opt/post-tracker/venv/bin/python app.py
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

Enable and start:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now post-tracker
```

---

## ⚙️ Configuration

Configure behavior via environment variables or the config block at the top of `app.py`:

| Variable | Default | Description |
|---|---|---|
| `HOST` | `127.0.0.1` | Bind address for Flask |
| `PORT` | `5000` | Port for Flask |
| `DB_PATH` | `<script_dir>/tracker.db` | Path to SQLite database file |
| `CAPTCHA_DIR` | `<script_dir>/captchas` | Temporary CAPTCHA image directory (`captcha_*.png` cleaned on bootstrap) |
| `SOLVED_DIR` | `<CAPTCHA_DIR>/solved` | Directory where accepted CAPTCHA solutions are moved |
| `COURIER_DIR` | `<script_dir>/couriers` | Directory for downloaded courier photos |
| `DEBUG_DIR` | `<script_dir>/debug` | Directory for HTML failure dumps (last 20 `.html` files kept) |
| `CAPTCHA_TIMEOUT` | `300` | Seconds to wait for manual CAPTCHA entry |

---

## 🧠 How Tracking & States Work

- **Tracking number validation:** Tracking numbers are validated with `^\d{13,24}$` (13–24 digits). Duplicate numbers return `409 Conflict` (`این مرسوله قبلاً ثبت شده است.`).
- **Delivered vs. inferred states:** Only `delivered` and `out_for_delivery` are detected from parsed tracking events (`DELIVERED_PATTERNS` and `OUT_FOR_DELIVERY_PATTERNS` on the highest-seq event). Other failure/terminal reasons (expired, captcha timeout, wrong captcha, tracking failed, worker exception) are inferred from emitted steps (`_fail_reason()` / `_terminal_reason()`).
- **Non-pausing out_for_delivery:** When the newest event matches `OUT_FOR_DELIVERY_PATTERNS` (and is not delivered), `run_tracking()` updates courier info and keeps `paused=0` so hourly checks continue.
- **CAPTCHA submission:** `POST /api/parcels/<int:pid>/captcha` requires a 4-digit code (`400` otherwise) and an active waiting run (`409` if `pid` is not in `ACTIVE` or no `CAPTCHA_EVENTS[pid]` is waiting).
- **Database integrity:** SQLite WAL mode, `PRAGMA foreign_keys=ON` (`ON DELETE CASCADE`), `ALTER TABLE` column checks in `init_db()`, event lookup/deduplication on `(parcel_id, seq, time_str)` plus a `UNIQUE(parcel_id, date_str, time_str, description)` constraint on events.

### State Machine

| Terminal step | `paused_reason` stored | Dashboard behavior |
|---|---|---|
| `delivered` | `delivered` | Green delivery card + popup + 6-month expiry tag when applicable |
| `expired` | `expired` | Muted "expired" badge |
| `captcha_wrong` | `wrong captcha` | Warning badge, Track now re-enabled |
| `timeout` | `captcha timeout` | Warning badge, Track now re-enabled |
| `error` | `tracking failed` | Warning badge, Track now re-enabled |
| `out_for_delivery` (not paused) | — | Blue courier card — hourly checks continue |

---

## 🌐 Routes & Endpoints

### Web Routes

| Route | Method | Description |
|---|---|---|
| `/` | GET | Dashboard — parcels list, CAPTCHA prompts, courier/out-for-delivery cards, delivery modal |
| `/parcel/<int:pid>` | GET | Detail page — live stepper/logs, event history, run history (404 if missing or delivered) |
| `/parcel/<int:pid>/delete` | POST | Delete a parcel and its events/runs/logs (409 if currently in `ACTIVE`) |
| `/logs` | GET | Log viewer with step, q, and limit (20–2000) filters, stats, recent failures, dev info |
| `/captchas/<path:name>` | GET | Serves temporary CAPTCHA PNGs from `CAPTCHA_DIR` |
| `/couriers/<path:name>` | GET | Serves downloaded courier images from `COURIER_DIR` |
| `/debug/` | GET | Serves `.html` debug dumps from `DEBUG_DIR` (blocks `/`, `\`, `..` with 404) |

### JSON API

| Method | Endpoint | Description |
|---|---|---|
| GET | `/api/parcels` | List all parcels ordered by `id DESC` |
| POST | `/api/parcels` | Create a parcel (13–24 digits) and start background tracking |
| GET | `/api/parcels/<int:pid>` | Get parcel record, events, and up to 30 recent runs |
| GET | `/api/parcels/<int:pid>/delivery` | Get day-grouped delivery history and courier metadata (409 if not delivered) |
| DELETE | `/api/parcels/<int:pid>` | Delete a parcel and cascade-delete events/runs/logs (409 if active) |
| POST | `/api/parcels/<int:pid>/track` | Unpause (if not delivered/expired) and start tracking (409 if delivered, expired, or active) |
| POST | `/api/parcels/<int:pid>/captcha` | Submit a 4-digit CAPTCHA code for an active waiting run (400 / 409 on invalid/inactive) |
| GET | `/api/status/<int:pid>` | Get running, done, and steps from `RUNS[pid]` |
| GET | `/api/active_status` | Get live/terminal summary for all entries currently in `RUNS` |

### Example — Add a Parcel

```bash
curl -X POST http://127.0.0.1:5000/api/parcels \
  -H "Content-Type: application/json" \
  -d '{"tracking_number":"123456789012345","label":"My Parcel"}'
```

### Example — Submit a CAPTCHA

```bash
curl -X POST http://127.0.0.1:5000/api/parcels/1/captcha \
  -H "Content-Type: application/json" \
  -d '{"code":"1234"}'
```

---

## 🗄️ Database Schema

The application uses SQLite with WAL mode to support concurrent reads and background writes.

### Tables

```sql
parcels(
  id, tracking_number UNIQUE, label, created_at,
  last_checked, last_success, last_error,
  paused, paused_reason,
  delivered, delivered_at,
  courier_name, courier_img
)

events(
  id, parcel_id FK, date_str, time_str, seq,
  description, location, first_seen,
  UNIQUE(parcel_id, date_str, time_str, description),
  FOREIGN KEY(parcel_id) REFERENCES parcels(id) ON DELETE CASCADE
)

runs(
  id, parcel_id FK, started_at, finished_at,
  success, error, new_events,
  FOREIGN KEY(parcel_id) REFERENCES parcels(id) ON DELETE CASCADE
)

logs(
  id, parcel_id, timestamp, step, message
)
```

### Database Features

- SQLite WAL mode for improved concurrent read/write behavior.
- Foreign key relationships between parcels and their associated records.
- Automatic cascading deletion of events, runs, and logs.
- Duplicate tracking event prevention on `(parcel_id, seq, time_str)`.
- Persistent tracking history across application restarts.

---

## 📁 Project Structure

```text
Manual-Iran-Post-Tracker/
├── app.py               # Single-file app: config, DB, scraper, scheduler, routes, DictLoader templates
├── tracker.db           # SQLite DB (created on first run; path configurable via DB_PATH)
├── captchas/
│   └── solved/          # Accepted CAPTCHA images renamed with <code_used>
├── couriers/            # Downloaded courier images
├── debug/               # HTML dumps from failed scrapes (last 20 .html files kept)
├── requirements.txt
├── LICENSE
└── README.md
```

The project intentionally keeps its implementation inside a single `app.py` file to simplify deployment on Termux and resource-constrained devices.

HTML templates are embedded in Python and loaded through Jinja's `DictLoader`. No separate `templates/` or `static/` directories are required.

---

## 🛠️ Development

Run the application with Flask debugging and automatic reloading:

```bash
FLASK_DEBUG=1 python app.py
```

### Scheduler Notes

- The built-in scheduler starts through the application's main entry point.
- When running under Gunicorn or another WSGI server, the scheduler is not automatically started. For production deployments, run the scheduler as a separate process or provide an entry point that calls `bootstrap()`.

### Useful Database Commands

```bash
# Inspect recent log entries
sqlite3 tracker.db \
  "SELECT timestamp, step, message FROM logs ORDER BY id DESC LIMIT 20;"

# Manually reactivate a paused parcel
sqlite3 tracker.db \
  "UPDATE parcels SET paused=0, paused_reason=NULL WHERE id=1;"

# Vacuum the database
sqlite3 tracker.db "VACUUM;"
```

---

## 🐛 Troubleshooting

### Hourly Tracking Doesn't Run

- Make sure you start the app via `python app.py` so `bootstrap()` starts the scheduler.
- External WSGI runners that skip `bootstrap()` won't start the scheduler.

### CAPTCHA Timed Out

- If `CAPTCHA_TIMEOUT` (`300s` by default) expires, the run records timeout and sets `paused=1`, `paused_reason='captcha timeout'`.
- Trigger tracking again when ready to solve a new CAPTCHA.

### No Results or Layout Mismatch

- Check `/logs` and open the linked `[debug/...html]` file in `debug/`.
- Up to 20 most recent `.html` dumps are retained.
- If the website structure has changed, review `parse_results()` and `build_form()`.

### CAPTCHA Image Is Blank or Too Small

- Iran Post may temporarily rate-limit requests.
- Wait ~1 minute, then click Track now to request a fresh CAPTCHA.
- Responses smaller than 50 bytes are treated as server errors.

### Invalid Tracking Number

- The application expects tracking numbers containing 13–24 digits.
- Remove spaces, hyphens, and non-numeric characters.

### SQLite Database Locked

- Increase the SQLite `busy_timeout` setting in `db()` or reduce concurrent worker activity.
- WAL mode should minimize most read/write conflicts.

### Application Is Slow Over LAN

- Iran Post response times vary with network conditions and ISP restrictions.
- The default request timeout is `REQUEST_TIMEOUT = (12, 25)` (12s connect / 25s read). Increase these values if the tracking website responds slowly.

---

## 🗺️ Roadmap

- [ ] Optional HTTP Basic Authentication
- [ ] Telegram delivery notifications
- [ ] ntfy push notifications
- [ ] Export tracking events to CSV and JSON
- [ ] Pluggable notification interface
- [ ] Optional OCR support (opt-in and disabled by default)
- [ ] Multi-language interface (currently Persian-only)

---

## 🤝 Contributing

Contributions, bug reports, and pull requests are welcome. Please follow these guidelines:

1. Keep the implementation inside `app.py` unless a refactoring is genuinely necessary.
2. Test both light and dark themes.
3. Test the interface on mobile devices, especially Android and Termux.
4. Do not introduce CAPTCHA bypass or automated CAPTCHA-solving functionality.
5. Update the README whenever application behavior changes.

---

## 📜 License

This project is licensed under the MIT License. See the `LICENSE` file for details.

---

## 🙏 Credits

- Iran Post — tracking data source (`tracking.post.ir`)
- Vazirmatn — Persian typeface by [@rastikerdar](https://github.com/rastikerdar)
- [Flask](https://flask.palletsprojects.com/) — web application framework
- [APScheduler](https://apscheduler.readthedocs.io/) — background scheduling
- [BeautifulSoup4](https://www.crummy.com/software/BeautifulSoup/) — HTML parsing
- [Requests](https://requests.readthedocs.io/) — HTTP communication

**Built with ❤️ using Python and Termux.**

---

## ⚠️ Final Warning

Manual-Iran-Post-Tracker interacts with a public website and stores parcel tracking numbers locally.

- Tracking information may be sensitive. Keep your database private, avoid exposing the dashboard to the public internet without authentication, and only track parcels you are authorized to access.
- Iran Post may change its website structure at any time, potentially breaking the scraping functionality. When this happens, inspect the `debug/` directory and update `parse_results()` or `build_form()` as necessary.
- Manual CAPTCHA verification is an intentional design decision, not a limitation.
