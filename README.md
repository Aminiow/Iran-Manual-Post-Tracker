# 📮 Flask Iran Manual Post Tracker

**Multi-user, self-hosted Iran Post parcel tracking dashboard with manual CAPTCHA verification.**

A Flask-based tracking platform designed for **Termux / Android**, **Raspberry Pi**, and **small Linux servers**.

**Version:** `1.16.0`

![License](https://img.shields.io/badge/License-MIT-yellow.svg)
![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)
![Termux](https://img.shields.io/badge/Termux-ready-green.svg)
![CAPTCHA](https://img.shields.io/badge/CAPTCHA-manual-orange.svg)
![Version](https://img.shields.io/badge/version-1.16.0-blue.svg)

> ⚠️ **Disclaimer:** This project is for personal use and self-hosted deployments. It is not affiliated with, endorsed by, or supported by Iran Post. Use responsibly and respect the target website's terms of service. CAPTCHA solving is intentionally manual. Automated CAPTCHA bypass is not part of this project.

---

## 📖 Table of Contents

- [Why Manual CAPTCHA?](#-why-manual-captcha)
- [What's New in v1.16](#-whats-new-in-v116)
- [Your Data Stays Local](#-your-data-stays-local)
- [Features](#-features)
- [Authentication & Roles](#-authentication--roles)
- [Security Model](#️-security-model)
- [Installation & Quick Start](#-installation--quick-start)
- [Deployment](#-deployment)
- [Configuration](#️-configuration)
- [How Tracking & States Work](#-how-tracking--states-work)
- [State Machine](#-state-machine)
- [Routes & Endpoints](#-routes--endpoints)
- [API Authentication](#-api-authentication)
- [Database Schema](#️-database-schema)
- [Migration from v1](#-migration-from-v1)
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

- It avoids unnecessary automated load on Iran Post's infrastructure.
- It keeps the codebase simple and easy to self-host.
- It avoids heavy machine-learning dependencies.
- It ensures CAPTCHA verification remains a deliberate user action.

You only solve a CAPTCHA when one is required.

If you need a fully automated CAPTCHA-solving solution, this project is not designed for that purpose.

---

## 🆕 What's New in v1.16

Version 1.16 is a major rewrite that transforms the original single-user tracker into a multi-user platform.

| Area | Version 1.x | Version 1.16 |
|------|-------------|--------------|
| Authentication | None | Session login + API keys |
| Users | Single implicit user | Multiple registered users |
| Roles | None | Owner / Admin / User |
| Parcel access | Global | Isolated per user |
| API security | Unauthenticated | Bearer token or session |
| Logs | Public | Role-restricted |
| User management | None | Admin / Owner panel |
| Profile management | None | Profile editing |
| API keys | None | Individual hashed API keys |
| CAPTCHA cleanup | Limited cleanup | Configurable retention |
| Debug access | Public | Owner/Admin only |
| Username availability | None | Real-time checking |

**New features:**

- User registration and login.
- Secure password hashing using Werkzeug.
- Real-time username availability checking.
- Owner, Admin, and User role system.
- Individual API keys for each account.
- Full per-user parcel, event, run, and log isolation.
- Admin panel with user management and statistics.
- Owner/Admin-only global log viewer.
- Profile editing and password changes.
- API key generation and rotation.
- Automatic cleanup of old solved CAPTCHA images.
- Restricted debug dump access.
- Improved login, registration, and account interfaces.
- Avatar, role badges, and toast notifications.

---

## 🔒 Your Data Stays Local

- **No telemetry:** No analytics, cloud tracking, or external account service.
- **Local database:** User accounts, parcel records, events, and logs are stored in SQLite.
- **Local files:** CAPTCHA images, courier photos, and debug dumps are stored on your device.
- **Minimal network footprint:** Tracking requests are sent to `tracking.post.ir`. The interface may also load the Vazirmatn font CSS from `cdn.jsdelivr.net`.
- **Password protection:** Passwords are stored as salted password hashes, never as plaintext.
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
| Hourly automatic tracking | APScheduler runs `hourly_job` using a cron trigger at `minute=0` in Iran time (UTC+03:30). |
| Manual CAPTCHA solving | Displays the 4-digit CAPTCHA image with a live countdown (`CAPTCHA_TIMEOUT`, default `300s`). |
| Smart pause and state handling | Handles delivery, expiration, CAPTCHA timeout, incorrect CAPTCHA, tracking failures, and worker exceptions. |
| Courier details | Captures courier names and downloads courier photos when a parcel is delivered or out for delivery. |
| Delivery history | Day-grouped event history modal for delivered parcels. |
| Expiry detection | Flags delivered parcels whose delivery timestamp is at least six calendar months old. |
| Admin panel | User management, statistics, logs, and debug tools. |
| Profile management | Update account information and password. |
| API key management | Generate or rotate individual API keys. |
| Logs and diagnostics | Filterable log viewer with search, counts, recent failures, database size, and uptime. |
| Post.ir visual style | Responsive Persian RTL interface using Vazirmatn. |
| Theme support | Automatic, light, and dark themes using `post-tracker-theme` in `localStorage`. |
| Live progress | Tracking stepper and live status polling on dashboard and parcel detail pages. |
| Local database | SQLite with WAL mode, foreign keys, cascading deletion, and duplicate event prevention. |
| Debug retention | Keeps a limited number of recent HTML failure dumps. |
| CAPTCHA retention | Automatically removes old solved CAPTCHA images based on the configured retention period. |

---

## 🔐 Authentication & Roles

The application requires authentication for dashboard and API access.

### Authentication

- **Dashboard:** Session-based login is required for protected routes.
- **API:** Requests can use `Authorization: Bearer <api_key>` or an authenticated session cookie.
- **Registration:** The first registered user becomes the owner. Subsequent users receive the `user` role.
- **Password storage:** Werkzeug password hashing with PBKDF2-SHA256 and a unique salt.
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

The **owner** has full administrative control. **Admins** can manage users and inspect system-wide information but cannot change user roles or delete accounts.

Regular **users** can only manage their own data.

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
| Session cookies | Signed, HttpOnly, SameSite=Lax cookies. |
| CAPTCHA retention | Automatic cleanup using `SOLVED_RETENTION_DAYS`. |
| Debug dumps | Owner/Admin-only access and path traversal protection. |
| Debug retention | Limited to the most recent 20 HTML files. |
| Network exposure | Defaults to `127.0.0.1`. |
| Process model | Single-process deployment is documented and required for in-memory tracking state. |

> **Important:** Setting `HOST=0.0.0.0` allows network access but does not disable authentication. Do not expose the application directly to the public internet without additional deployment protections such as HTTPS, firewall restrictions, and secure secret management.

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

On Termux, activate the environment using the same command.

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

`requirements.txt`:

```txt
flask>=3.0
werkzeug>=3.0
requests>=2.31
beautifulsoup4>=4.12
apscheduler>=3.10
```

### 4. Start the application

```bash
python app.py
```

Open the dashboard:

http://127.0.0.1:5000

### 5. Create your account

1. Open the registration page.
2. Choose a username and password.
3. Enter your full name and contact information.
4. Register your account.

- The first registered user automatically becomes the **Owner**.
- Subsequent registrations create regular **User** accounts.

> ⚠️ **Important process note:** The built-in `BackgroundScheduler` starts through `bootstrap()` when running `python app.py`. Tracking state such as `RUNS`, `ACTIVE`, `CAPTCHA_EVENTS`, and `CAPTCHA_CODES` is held in process memory. Run the application as a single process. Do not use multiple worker processes with Gunicorn or similar servers unless the architecture is changed to support shared state and a separate scheduler.

---## 📱 Deployment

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
Description=Iran Manual Post Tracker
After=network-online.target

[Service]
WorkingDirectory=/opt/Iran-Manual-Post-Tracker
Environment=HOST=127.0.0.1
Environment=PORT=5000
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

---

## ⚙️ Configuration

Configure the application through environment variables or the configuration block at the top of `app.py`.

| Variable | Default | Description |
|----------|---------|-------------|
| `HOST` | `127.0.0.1` | Flask bind address. |
| `PORT` | `5000` | Flask listening port. |
| `DB_PATH` | `<script_dir>/tracker.db` | SQLite database location. |
| `CAPTCHA_DIR` | `<script_dir>/captchas` | Temporary CAPTCHA image directory. |
| `SOLVED_DIR` | `<CAPTCHA_DIR>/solved` | Accepted CAPTCHA image directory. |
| `COURIER_DIR` | `<script_dir>/couriers` | Downloaded courier photos. |
| `DEBUG_DIR` | `<script_dir>/debug` | HTML failure dump directory. |
| `CAPTCHA_TIMEOUT` | `300` | Maximum seconds to wait for manual CAPTCHA entry. |
| `SOLVED_RETENTION_DAYS` | `7` | Retention period for solved CAPTCHA images. |

The default bind address is intentionally restricted to localhost.

---

## 🧠 How Tracking & States Work

### Tracking number validation

Tracking numbers are validated using:

```regex
^\d{13,24}$
```

Only numbers containing 13–24 digits are accepted.

Duplicate tracking numbers are rejected with `409 Conflict`.

### User-scoped tracking

Each parcel belongs to a user through its `user_id`.

- Regular users can access only their own parcels.
- Admins and Owners can inspect system-wide parcel information.
- API responses are restricted according to the authenticated user's permissions.
- Events, runs, and tracking operations are accessed through their associated parcel ownership.

### Delivered and inferred states

Only `delivered` and `out_for_delivery` are detected from parsed tracking events using `DELIVERED_PATTERNS` and `OUT_FOR_DELIVERY_PATTERNS`.

Other terminal conditions — including expiration, CAPTCHA timeout, incorrect CAPTCHA, tracking failure, and worker exceptions — are inferred from emitted tracking steps.

### Out-for-delivery behavior

When the newest tracking event matches `OUT_FOR_DELIVERY_PATTERNS` and is not delivered:

- Courier information is updated.
- A courier card is displayed.
- The parcel remains active.
- Hourly tracking continues.

### CAPTCHA submission

`POST /api/parcels/<int:pid>/captcha` requires a four-digit CAPTCHA code.

- `400` — Invalid CAPTCHA format.
- `409` — No active tracking run or no waiting CAPTCHA event.
- Successful submission resumes the waiting tracking operation.

### Database integrity

The application uses:

- SQLite WAL mode.
- Foreign key enforcement.
- Cascading deletion for related records.
- Schema checks and migrations through `init_db()`.
- Duplicate event prevention.

---

## 🔄 State Machine

| Terminal step | Stored `paused_reason` | Dashboard behavior |
|---------------|------------------------|--------------------|
| `delivered` | `delivered` | Delivery card, history popup, and expiry tag when applicable. |
| `expired` | `expired` | Muted expired badge. |
| `captcha_wrong` | `wrong captcha` | Warning badge; **Track now** re-enabled. |
| `timeout` | `captcha timeout` | Warning badge; **Track now** re-enabled. |
| `error` | `tracking failed` | Warning badge; **Track now** re-enabled. |
| `out_for_delivery` | — | Blue courier card; hourly checks continue. |

---

## 🌐 Routes & Endpoints

### Authentication routes

| Route | Method | Description |
|-------|--------|-------------|
| `/register` | GET / POST | Register a new account. First user becomes Owner. |
| `/login` | GET / POST | Authenticate and create a session. |
| `/logout` | POST | End the current session. |
| `/api/username-available?u=alice` | GET | Check username availability. |
| `/account` | GET / POST | Edit profile information and password. |
| `/account/api-key` | POST | Generate or rotate the current user's API key. |

### Admin and Owner routes

| Route | Method | Description |
|-------|--------|-------------|
| `/admin` | GET | Administrative dashboard and statistics. |
| `/admin/users` | GET | Search and view registered users. |
| `/admin/users/<int:uid>` | GET / POST | View or edit a user. Owner can manage roles and delete users. |
| `/admin/users/<int:uid>/api-key` | POST | Rotate another user's API key. |
| `/admin/logs` | GET | Global log viewer with filters. |
| `/admin/debug` | GET | List and inspect debug dumps. |

### Existing web routes

| Route | Method | Description |
|-------|--------|-------------|
| `/` | GET | User dashboard with their parcels and tracking information. |
| `/parcel/<int:pid>` | GET | Parcel detail page with live progress and history. |
| `/parcel/<int:pid>/delete` | POST | Delete a parcel and its associated records. |
| `/logs` | GET | Legacy route, if enabled; global logs should be restricted to administrators. |
| `/captchas/<path:name>` | GET | Serve temporary CAPTCHA images. |
| `/couriers/<path:name>` | GET | Serve courier images. |
| `/debug/<path:name>` | GET | Serve restricted debug HTML dumps. |

### JSON API

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/api/parcels` | List parcels accessible to the authenticated user. |
| POST | `/api/parcels` | Create a parcel and start tracking. |
| GET | `/api/parcels/<int:pid>` | Get a parcel, events, and recent runs. |
| GET | `/api/parcels/<int:pid>/delivery` | Get delivery history and courier metadata. |
| DELETE | `/api/parcels/<int:pid>` | Delete a parcel and associated records. |
| POST | `/api/parcels/<int:pid>/track` | Resume tracking when permitted. |
| POST | `/api/parcels/<int:pid>/captcha` | Submit a CAPTCHA for an active tracking run. |
| GET | `/api/status/<int:pid>` | Get tracking progress and current status. |
| GET | `/api/active_status` | Get active tracking summaries accessible to the user. |

Route availability and exact response codes should be kept synchronized with the implementation in `app.py`.

---

## 🔑 API Authentication

API requests support Bearer token authentication.

### 1. Generate an API key

1. Log in to your account.
2. Open `/account`.
3. Select the API key generation option.
4. Copy and securely save the generated key.

> **Important:** The plaintext API key is displayed only once. If you lose it, generate a new key.

### 2. Use your API key

```bash
curl \
  -H "Authorization: Bearer ipt_xxx..." \
  http://127.0.0.1:5000/api/parcels
```

**Example — Add a parcel**

```bash
curl -X POST http://127.0.0.1:5000/api/parcels \
  -H "Authorization: Bearer ipt_xxx..." \
  -H "Content-Type: application/json" \
  -d '{"tracking_number":"123456789012345","label":"My Parcel"}'
```

**Example — Submit a CAPTCHA**

```bash
curl -X POST http://127.0.0.1:5000/api/parcels/1/captcha \
  -H "Authorization: Bearer ipt_xxx..." \
  -H "Content-Type: application/json" \
  -d '{"code":"1234"}'
```

### API key security

- Never share your API key.
- Do not commit API keys to Git.
- Do not include API keys in screenshots or public logs.
- Rotate your key immediately if it is exposed.
- Use HTTPS when accessing the application over an untrusted network.

---## 🗄️ Database Schema

The application uses SQLite with WAL mode.

### Users

```sql
users(
  id INTEGER PRIMARY KEY,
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
  id,
  tracking_number UNIQUE,
  label,
  created_at,
  last_checked,
  last_success,
  last_error,
  paused,
  paused_reason,
  delivered,
  delivered_at,
  courier_name,
  courier_img,
  user_id REFERENCES users(id) ON DELETE CASCADE
)
```

### Events

```sql
events(
  id,
  parcel_id,
  date_str,
  time_str,
  seq,
  description,
  location,
  first_seen,
  FOREIGN KEY(parcel_id) REFERENCES parcels(id) ON DELETE CASCADE
)
```

### Runs

```sql
runs(
  id,
  parcel_id,
  started_at,
  finished_at,
  success,
  error,
  new_events,
  FOREIGN KEY(parcel_id) REFERENCES parcels(id) ON DELETE CASCADE
)
```

### Logs

```sql
logs(
  id,
  parcel_id,
  user_id,
  timestamp,
  step,
  message,
  FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE SET NULL
)
```

### Database features

- SQLite WAL mode for concurrent read/write behavior.
- User-to-parcel ownership relationships.
- Cascading deletion of related parcel records.
- Persistent tracking history.
- Unique username and API key hash constraints.
- Password hashes instead of plaintext passwords.
- Duplicate event prevention.

---

## 🔄 Migration from v1

Version 1.16 introduces user accounts and per-user data isolation.

Existing v1 databases may be migrated through `init_db()`, which adds the required user-related columns.

However, existing parcels must be assigned to an account.

### Migration steps

1. Back up your existing database.
2. Update the application to v1.16.
3. Start the application.
4. Register your first account. It becomes the Owner.
5. Stop the application.
6. Assign your existing parcels and logs to the Owner.

Assuming the first Owner has ID `1`:

```sql
UPDATE parcels
SET user_id = 1
WHERE user_id IS NULL;

UPDATE logs
SET user_id = 1
WHERE user_id IS NULL;
```

7. Restart the application.

> ⚠️ **Important migration warning:** Do not assume that adding a `user_id` column automatically assigns existing records to the first registered user. Verify the migration logic and database constraints before using an existing v1 database.

Always keep a backup:

```bash
cp tracker.db tracker.db.backup
```

---

## 📁 Project Structure

```
Iran-Manual-Post-Tracker/
├── app.py
├── requirements.txt
├── README.md
├── LICENSE
├── .gitignore
│
├── tracker.db              # Created automatically
├── captchas/
│   └── solved/
├── couriers/
└── debug/
```

`requirements.txt`

```txt
flask>=3.0
werkzeug>=3.0
requests>=2.31
beautifulsoup4>=4.12
apscheduler>=3.10
```

`.gitignore`

```gitignore
tracker.db
tracker.db-*
captchas/
couriers/
debug/
__pycache__/
*.pyc
venv/
.venv/
.env
```

The implementation is intentionally maintained in a single `app.py` file to simplify deployment on Termux and resource-constrained devices.

HTML templates are embedded in Python and loaded using Jinja's `DictLoader`. Separate `templates/` and `static/` directories are not required.

---

## 🛠️ Development

Run the application:

```bash
python app.py
```

### Scheduler notes

- The built-in scheduler starts through `bootstrap()`.
- The scheduler and tracking state are process-local.
- Multiple application worker processes are not supported by the current architecture.
- External WSGI runners that skip `bootstrap()` will not automatically start the scheduler.

For production deployment, retain the documented single-process model or redesign the scheduler and shared tracking state before introducing multiple workers.

### Useful database commands

Inspect recent logs:

```bash
sqlite3 tracker.db \
  "SELECT timestamp, step, message FROM logs ORDER BY id DESC LIMIT 20;"
```

Manually reactivate a parcel:

```bash
sqlite3 tracker.db \
  "UPDATE parcels SET paused=0, paused_reason=NULL WHERE id=1;"
```

Inspect registered users:

```bash
sqlite3 tracker.db \
  "SELECT id, username, role, active FROM users;"
```

Vacuum the database:

```bash
sqlite3 tracker.db "VACUUM;"
```

---

## 🐛 Troubleshooting

### Registration is unavailable

- Check whether the application is running.
- Verify that the database is writable.
- Check whether the username is already registered.
- Inspect application logs for database errors.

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

- Start the application using `python app.py`.
- Ensure `bootstrap()` starts the scheduler.
- Do not run multiple application processes with independent scheduler instances.

### CAPTCHA timed out

- The default `CAPTCHA_TIMEOUT` is 300 seconds.
- When the timer expires, the run records a timeout and pauses the parcel.
- Trigger tracking again to request a new CAPTCHA.

### No tracking results or layout mismatch

- Check the administrative logs if you have permission.
- Inspect the retained debug HTML files.
- If the Iran Post website structure changes, review `parse_results()` and `build_form()`.

### CAPTCHA image is blank or too small

- Iran Post may temporarily rate-limit requests.
- Wait approximately one minute and request a fresh CAPTCHA.
- Check the application logs for HTTP or image-processing errors.

### SQLite database locked

- Check SQLite's `busy_timeout` configuration.
- Reduce concurrent database operations.
- Keep the single-process deployment model.

### Application is slow over LAN

- Iran Post response times depend on network conditions and ISP restrictions.
- Check the configured request timeout.
- Verify that the host device has a stable network connection.

---

## 🗺️ Roadmap

- [ ] Optional HTTP Basic Authentication for reverse-proxy deployments
- [ ] Telegram delivery notifications
- [ ] ntfy push notifications
- [ ] Export tracking events to CSV and JSON
- [ ] Pluggable notification interface
- [ ] Optional OCR support (opt-in and disabled by default)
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
7. Do not introduce CAPTCHA bypass or automated CAPTCHA-solving functionality.
8. Update the README whenever application behavior changes.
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
- **BeautifulSoup4** — HTML parsing
- **Requests** — HTTP communication

Built with ❤️ using Python and Termux.

---

## ⚠️ Final Warning

Iran-Manual-Post-Tracker interacts with a public website and stores account and parcel information locally.

- Tracking information may be sensitive. Only track parcels you are authorized to access.
- Keep your database and backup files private.
- Never share your passwords or API keys.
- Avoid exposing the dashboard to the public internet without appropriate HTTPS, firewall, and deployment protections.
- Admin and Owner accounts have access to sensitive system-wide information. Protect their credentials carefully.
- Iran Post may change its website structure at any time, potentially breaking the scraping functionality.
- Manual CAPTCHA verification is an intentional design decision, not a limitation.

---

Thank you for using **Iran-Manual-Post-Tracker**! 📮
