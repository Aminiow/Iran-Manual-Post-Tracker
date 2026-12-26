# Iran Post Tracker · رهگیر مرسوله پست ایران

**A self-hosted parcel tracker for the Iranian post (tracking.post.ir): a Flask web app plus a Telegram bot, backed by a SQLCipher-encrypted database.**

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![Python 3.8+](https://img.shields.io/badge/Python-3.8%2B-blue)
![Platform: Linux](https://img.shields.io/badge/Platform-Linux-informational)
![Framework: Flask](https://img.shields.io/badge/Flask-web-orange)
![Bot: Telethon](https://img.shields.io/badge/Telegram%20bot-Telethon-blueviolet)

> **فارسی را بخوانید ↓** — this README is bilingual. English first, [Persian below](#فارسی).

A single backend powers both a responsive web UI and a Telegram bot. All parcel
data, notification history and settings are stored **encrypted at rest** with
SQLCipher. Everything runs on your own Linux server — nothing is sent to any
third party except the requests to the postal site itself.

- Web UI documentation: [README_SITE.md](README_SITE.md)
- Telegram bot documentation: [bot/README.md](bot/README.md)

---

## Table of contents

- [Features](#features)
- [Architecture](#architecture)
- [Project structure](#project-structure)
- [Requirements](#requirements)
- [Installation (Linux server)](#installation-linux-server)
- [Configuration](#configuration)
- [Running](#running)
- [Production: systemd + nginx](#production-systemd--nginx)
- [Telegram bot](#telegram-bot)
- [HTTP & API surface](#http--api-surface)
- [Security notes](#security-notes)
- [Testing](#testing)
- [License](#license)
- [فارسی](#فارسی)

---

## Features

- **Parcel tracking** with a full status timeline and a printable receipt view.
- **Accurate status detection** — including *delivered*, *expired* (>6 months) and
  *invalid / unavailable* tracking numbers, classified from the postal site's real
  responses.
- **Auto + manual CAPTCHA** handling (the postal site gates lookups behind an SVG
  captcha; it can be solved automatically or entered by a human).
- **Scheduled background checks** (APScheduler hourly cron) that **self-suspend**
  when every parcel is at a terminal state and resume when a new active parcel arrives.
- **Accounts & roles** — registration, login, password reset, an admin panel, and
  7-day **guest** accounts that log in with a random key.
- **Notifications** — a per-user history, email via SMTP, and Telegram delivery
  (the shared bot or each user's **own bot token**).
- **Proxy support** with ping + failover for outbound traffic.
- **Live status** over a WebSocket (`/ws`) and `/api/live`.
- **Encrypted at rest** with SQLCipher; the app refuses to fall back to plaintext SQLite.

## Architecture

`app.py` creates the single Flask `app` and shared state, then the modules
register their routes onto it. There are two layers:

- **`core/`** — the original, tightly-coupled features sharing one namespace
  (database, auth, tracking, parsing, scheduling, admin, accounts).
- **`modules/`** — newer, self-contained features (security, moderation, mailer,
  vault, proxy/net, bot runner/API, guest accounts, live UI, etc.).

The **Telegram bot** (`bot/bot.py`, Telethon) is a separate process. It never
opens the database; it calls the site's private API at `SITE_URL/api/bot/...`,
authenticated with `BOT_SECRET`.

## Project structure

```
manual37/
├── app.py              # Entry point: Flask app, config, wires modules, runs server
├── features.py         # Feature flags
├── check_services.py   # CLI: test SMTP email + Telegram end-to-end
├── encrypt_db.py       # CLI: (re)encrypt a plaintext SQLite DB with SQLCipher
├── requirements.txt    # Python dependencies (incl. sqlcipher3)
├── .env.example        # Example configuration
├── core/               # Original features (shared namespace)
│   ├── database.py     #   SQLCipher connection + db() context manager
│   ├── startup.py      #   bootstrap / first-run schema creation + data location
│   ├── auth.py         #   current_user, session/role helpers
│   ├── accounts.py     #   /register /login /forgot /reset /account + service worker
│   ├── parsing.py      #   parse tracking.post.ir (statuses, timeline, rejections)
│   ├── tracking.py     #   fetch + save parcel events
│   ├── parcels.py      #   parcel business rules (expiry, delivery, etc.)
│   ├── schedule.py     #   APScheduler hourly cron + manual run wave state
│   ├── admin.py        #   admin helpers + admin pages
│   ├── api.py          #   uniform JSON error envelope
│   ├── errors.py       #   error handlers + template context
│   └── docs.py         #   in-app documentation content + sample data
├── modules/            # Newer features
│   ├── dbcrypt.py      #   Mandatory SQLCipher driver (never plaintext SQLite)
│   ├── envfile.py      #   STORE_DATA_INSIDE: data in folder vs. private dirs
│   ├── hardening.py    #   CSRF, session reset on password change, ownership checks
│   ├── security.py     #   IP ban, signup limit, API-key expiry/limit, headers
│   ├── moderation.py   #   warnings, account bans, IP bans (owner/admin)
│   ├── guests.py       #   7-day guest accounts with a random key
│   ├── confirm.py      #   email confirmation links
│   ├── mailer.py       #   SMTP email (prints to console if SMTP unset)
│   ├── net.py          #   optional socks5/http proxy for Telegram + mail
│   ├── vault.py        #   encrypts bot tokens (TOKEN_KEY or secret.key)
│   ├── ownbot.py       #   per-user own bot token for event alerts
│   ├── botapi.py       #   linking page + private API used by bot/bot.py
│   ├── botrunner.py    #   starts bot/bot.py + serves the proxy manager
│   ├── history.py      #   single place recording every sent notification
│   ├── profile.py      #   extra account details + clearing notification history
│   ├── audit.py        #   security-review fixes (limits, identity clashes, photos)
│   ├── ui.py           #   settings, logs, per-user time, live status, /ws websocket
│   └── api_more.py     #   API for newer features + its docs page
├── templates/          # Jinja2 pages (web UI)
├── static/             # app.css, app.js, ui.js, csrf.js, bidi.js (RTL/LTR)
├── bot/                # Telegram bot (Telethon) + its README
└── tests/              # pytest suite
```

## Requirements

- Linux server (Debian/Ubuntu shown; any distro works) with **Python 3.8+**.
- **SQLCipher** system library + headers (the app is encrypted-only).
- A C toolchain to build the `sqlcipher3` binding.

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-dev build-essential \
                    libsqlcipher0 libsqlcipher-dev
```

> On other distros the SQLCipher package is `sqlcipher` / `sqlcipher-devel`.

## Installation (Linux server)

```bash
git clone https://github.com/Aminiow/Iran-Manual-Post-Tracker.git
cd Iran-Manual-Post-Tracker

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

If `pip` cannot build `sqlcipher3` from source, install the prebuilt wheel instead:

```bash
pip install sqlcipher3-binary
```

Run the test suite to confirm the environment:

```bash
pip install pytest
python -m pytest tests
```

## Configuration

The app reads configuration from environment variables. On first start it creates
its `.env` and, if no `DB_PASSWORD` exists, generates a strong one — **back that
file up; without it the encrypted database is unrecoverable.**

| Variable | Purpose | Default |
|---|---|---|
| `STORE_DATA_INSIDE` | `TRUE` = keep data in the project folder; `FALSE` = XDG private dirs (`~/.config/manual34`, `~/.local/share/manual34`) | `TRUE` |
| `HOST` / `PORT` | Bind address / port | `127.0.0.1` / `5000` |
| `DB_PATH` | Database file location | `./tracker.db` |
| `DB_PASSWORD` | SQLCipher key | auto-generated |
| `SECRET_KEY` | Flask session signing key (set a long random value to keep sessions across restarts) | random per boot |
| `AUTO_CAPTCHA` | `1` auto-solve the SVG captcha, `0` always require manual entry | `1` |
| `CAPTCHA_TIMEOUT` | Seconds the manual captcha box waits | `300` |
| `HOURLY_DISABLED` | `1` to disable the hourly re-track cron | `0` |
| `BOT_USERNAME` / `BOT_SECRET` | Telegram link (shared secret between site and bot) | — |
| `API_ID` / `API_HASH` / `BOT_TOKEN` | Telethon credentials (for `bot/bot.py`) | — |
| `SITE_URL` | Base URL the bot calls back into | — |
| `SMTP_HOST` / `SMTP_PORT` / `SMTP_USER` / `SMTP_PASS` / `SMTP_FROM` | Email; if unset, mail is printed to the console | — |
| `PUBLIC_URL` | Address used inside email links | — |
| `PROXY_URL` | `socks5://…` or `http://…` for outbound Telegram + mail (not used for postal requests) | — |
| `TOKEN_KEY` | Key for encrypting stored bot tokens (else a generated `secret.key`) | — |

Do **not** commit `.env`, `secret.key`, the database, or `captchas/` — they are
already in `.gitignore`.

## Running

The app uses a threaded server and manages its own background scheduler and bot
subprocess, so the simplest correct way to run it is directly:

```bash
source .venv/bin/activate
python app.py
# → http://127.0.0.1:5000
```

Keep it to **one process** — running multiple workers would start the hourly
scheduler and the bot more than once.

## Production: systemd + nginx

Run the app as a dedicated service user behind nginx (TLS + reverse proxy).

Create a system user and place the project at `/opt/iran-post-tracker` with a
virtualenv at `/opt/iran-post-tracker/.venv`.

**`/etc/systemd/system/iran-post-tracker.service`**

```ini
[Unit]
Description=Iran Post Tracker (Flask + bot)
After=network.target

[Service]
Type=simple
User=iranpost
WorkingDirectory=/opt/iran-post-tracker
Environment=HOST=127.0.0.1
Environment=PORT=5000
ExecStart=/opt/iran-post-tracker/.venv/bin/python app.py
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now iran-post-tracker
sudo journalctl -u iran-post-tracker -f
```

**nginx** (TLS terminated here, app stays on localhost):

```nginx
server {
    listen 443 ssl http2;
    server_name tracker.example.com;

    ssl_certificate     /etc/letsencrypt/live/tracker.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/tracker.example.com/privkey.pem;

    location / {
        proxy_pass http://127.0.0.1:5000;
        proxy_set_header Host              $host;
        proxy_set_header X-Real-IP         $remote_addr;
        proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        # WebSocket support (/ws)
        proxy_http_version 1.1;
        proxy_set_header Upgrade    $http_upgrade;
        proxy_set_header Connection "upgrade";
    }
}
```

> If the app needs to trust these proxy headers (client IP, scheme), add
> `ProxyFix` middleware to `app.py`. Obtain TLS with
> `sudo certbot --nginx -d tracker.example.com`.

## Telegram bot

See **[bot/README.md](bot/README.md)**. In short: create a bot with
`@BotFather`, get `API_ID`/`API_HASH` at my.telegram.org, set `BOT_USERNAME` +
`BOT_SECRET` on the site and `API_ID`/`API_HASH`/`BOT_TOKEN`/`BOT_SECRET`/`SITE_URL`
for the bot, then `python bot/bot.py`. Commands: `/list`, `/add CODE`,
`/show CODE`, `/remove CODE`, `/password NEW`, `/unlink`, `/help`.

## HTTP & API surface

- **Pages:** `/` (home), `/register`, `/login`, `/forgot`, `/reset/<token>`,
  `/account`, `/notifications`, `/guest`, `/telegram`, `/mybot`, `/docs`,
  `/docs/more`, and admin pages `/admin`, `/admin/users/<id>`, `/admin/settings`,
  `/admin/proxies`, `/admin/moderation`.
- **API:** `/api/...` (parcel + feature endpoints with a uniform JSON error
  envelope), `/api/live` (poll), `/api/admin/moderate`, and the private
  `/api/bot/...` used by the bot.
- **Realtime:** `/ws` WebSocket for live status.

## Security notes

- **SQLCipher is mandatory** — the DB is encrypted at rest; there is no plaintext
  fallback.
- **Back up the private `.env` (its `DB_PASSWORD`) and `secret.key`** with the
  database. Losing them makes the data unrecoverable / logs users out of tokens.
- Serve over **HTTPS** and keep the app bound to `127.0.0.1` behind a reverse proxy.
- CSRF protection, session reset on password change, ownership checks, IP bans,
  signup limits and API-key expiry are built in (`modules/hardening.py`,
  `modules/security.py`).
- Run `python check_services.py you@example.com` to verify email + Telegram wiring.

## Testing

```bash
pip install pytest
python -m pytest tests
```

## License

Released under the [MIT License](LICENSE).

---

<a name="فارسی"></a>
# فارسی

**رهگیر مرسولهٔ پست ایران (tracking.post.ir) به‌صورت خودمیزبان: یک وب‌اپ Flask به‌همراه ربات تلگرام، با پایگاه‌دادهٔ رمزنگاری‌شدهٔ SQLCipher.**

یک بک‌اند واحد هم رابط وب و هم ربات تلگرام را تغذیه می‌کند. همهٔ داده‌های مرسوله،
تاریخچهٔ اعلان‌ها و تنظیمات **با SQLCipher در حالت ذخیره رمزنگاری** می‌مانند.
همهٔ این‌ها روی سرور لینوکس خودتان اجرا می‌شود و هیچ داده‌ای — جز درخواست‌های خودِ
سایت پست — به شخص ثالثی فرستاده نمی‌شود.

- مستندات وب‌سایت: [README_SITE.md](README_SITE.md)
- مستندات ربات تلگرام: [bot/README.md](bot/README.md)

## امکانات

- **رهگیری مرسوله** با خط زمانی کامل وضعیت‌ها و نمای رسید قابل چاپ.
- **تشخیص دقیق وضعیت** — شامل *تحویل‌شده*، *منقضی* (بیش از ۶ ماه) و *نامعتبر/غیرقابل‌دسترس*،
  بر پایهٔ پاسخ واقعی سایت پست.
- **کد امنیتی (CAPTCHA) خودکار و دستی** (سایت جست‌وجو را پشت یک کد SVG قفل می‌کند؛
  می‌تواند خودکار حل شود یا دستی وارد گردد).
- **بررسی زمان‌بندی‌شدهٔ پس‌زمینه** (کرون ساعتی APScheduler) که وقتی همهٔ مرسوله‌ها
  به وضعیت نهایی می‌رسند **خودکار متوقف** و با ورود یک مرسولهٔ فعال جدید از سر گرفته می‌شود.
- **حساب‌ها و نقش‌ها** — ثبت‌نام، ورود، بازنشانی رمز، پنل مدیر و حساب‌های **مهمان** ۷ روزه
  با ورود با کلید تصادفی.
- **اعلان‌ها** — تاریخچهٔ هر کاربر، ایمیل از طریق SMTP و ارسال تلگرامی (ربات مشترک یا
  **توکن ربات شخصی** هر کاربر).
- **پشتیبانی از پروکسی** با سنجش تأخیر و انتقال خودکار برای ترافیک خروجی.
- **وضعیت زنده** روی WebSocket (`/ws`) و `/api/live`.
- **رمزنگاری در حالت ذخیره** با SQLCipher؛ برنامه هرگز به SQLite بدون رمزنگاری باز نمی‌گردد.

## معماری

`app.py` یک `app` فِلَک مشترک و وضعیت مشترک را می‌سازد و سپس ماژول‌ها مسیرهای خود را
روی آن ثبت می‌کنند. دو لایه وجود دارد:

- **`core/`** — امکانات اصلی و به‌هم‌پیوسته با یک namespace مشترک (دیتابیس، احراز هویت،
  رهگیری، پارس، زمان‌بندی، مدیر، حساب‌ها).
- **`modules/`** — امکانات جدیدتر و مستقل (امنیت، مدیریت، ایمیل، گاوصندوق، پروکسی،
  اجراساز/API ربات، حساب مهمان، رابط زنده و …).

**ربات تلگرام** (`bot/bot.py` با Telethon) یک پروسهٔ جداست و هرگز دیتابیس را باز نمی‌کند؛
به API خصوصی سایت در `SITE_URL/api/bot/...` با احراز هویت `BOT_SECRET` فراخوانی می‌کند.

ساختار پوشه‌ها و نقش هر فایل در بخش **[Project structure](#project-structure)** (بالا) آمده است.

## پیش‌نیازها

- سرور لینوکس (دبیان/اوبونتو نشان داده شده؛ هر توزیعی کار می‌کند) با **Python 3.8+**.
- کتابخانه و هدرهای سیستمی **SQLCipher** (برنامه فقط رمزنگاری‌شده است).
- یک ابزارک C برای ساخت binding مربوط به `sqlcipher3`.

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-dev build-essential \
                    libsqlcipher0 libsqlcipher-dev
```

## نصب (روی سرور لینوکس)

```bash
git clone https://github.com/Aminiow/Iran-Manual-Post-Tracker.git
cd Iran-Manual-Post-Tracker

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

اگر `pip` نتوانست `sqlcipher3` را از سورس بسازد، چرخ پیش‌ساخته را نصب کنید:
`pip install sqlcipher3-binary`.

## پیکربندی

برنامه تنظیمات را از متغیرهای محیطی می‌خواند. در نخستین اجرا، فایل `.env` را می‌سازد و
اگر `DB_PASSWORD` وجود نداشته باشد یک رمز قوی تولید می‌کند — **از آن نسخهٔ پشتیبان بگیرید؛
بدون آن، دیتابیسِ رمزنگاری‌شده قابل بازیابی نخواهد بود.**

متغیرهای اصلی: `STORE_DATA_INSIDE`، `HOST`/`PORT`، `DB_PATH`، `DB_PASSWORD`، `SECRET_KEY`،
`AUTO_CAPTCHA`، `CAPTCHA_TIMEOUT`، `HOURLY_DISABLED`، `BOT_USERNAME`/`BOT_SECRET`،
`API_ID`/`API_HASH`/`BOT_TOKEN`/`SITE_URL`، تنظیمات `SMTP_*`، `PUBLIC_URL`، `PROXY_URL` و
`TOKEN_KEY`. جدول کامل در بخش [Configuration](#configuration) بالا آمده است.

فایل‌های `.env`، `secret.key`، دیتابیس و `captchas/` را وارد مخزن نکنید — این‌ها از
پیش در `.gitignore` هستند.

## اجرا

برنامه از یک سرور چندریسمانی استفاده می‌کند و زمان‌بند پس‌زمینه و پروسهٔ فرزندِ ربات را
خود مدیریت می‌کند، پس ساده‌ترین روش درست اجرا، اجرای مستقیم است:

```bash
source .venv/bin/activate
python app.py
# → http://127.0.0.1:5000
```

آن را در **یک پروسه** نگه دارید؛ اجرای چند worker باعث می‌شود زمان‌بند ساعتی و ربات
بیش از یک بار اجرا شوند.

## محیط عملیاتی: systemd + nginx

برنامه را با یک کاربر سرویس اختصاصی و پشت nginx (TLS + پروکسی معکوس) اجرا کنید. یک
`systemd unit` که `python app.py` را از داخل venv اجرا می‌کند بسازید و nginx را روی
`127.0.0.1:5000` با پشتیبانی WebSocket و TLS (certbot) تنظیم کنید — نمونهٔ کامل در بخش
[Production](#production-systemd--nginx) بالا آمده است.

## ربات تلگرام

بخش **[bot/README.md](bot/README.md)** را ببینید. خلاصه: با `@BotFather` یک ربات بسازید،
`API_ID`/`API_HASH` را از my.telegram.org بگیرید، روی سایت `BOT_USERNAME` و `BOT_SECRET` و
برای ربات `API_ID`/`API_HASH`/`BOT_TOKEN`/`BOT_SECRET`/`SITE_URL` را تنظیم کنید، سپس
`python bot/bot.py` را اجرا کنید. دستورهای ربات: `/list`، `/add CODE`، `/show CODE`،
`/remove CODE`، `/password NEW`، `/unlink`، `/help`.

## مسیرها و API

- **صفحه‌ها:** `/` (خانه)، `/register`، `/login`، `/forgot`، `/reset/<token>`، `/account`،
  `/notifications`، `/guest`، `/telegram`، `/mybot`، `/docs`، `/docs/more` و صفحه‌های مدیر
  `/admin`، `/admin/users/<id>`، `/admin/settings`، `/admin/proxies`، `/admin/moderation`.
- **API:** `/api/...` با پاکت خطای JSON یکدست، `/api/live`، `/api/admin/moderate` و
  API خصوصی `/api/bot/...` که ربات استفاده می‌کند.
- **بلادرنگ:** WebSocket روی `/ws` برای وضعیت زنده.

## نکات امنیتی

- **SQLCipher اجباری است** — دیتابیس در حالت ذخیره رمزنگاری می‌شود و بازگشت به متنِ آزاد وجود ندارد.
- **از `.env` خصوصی (یعنی `DB_PASSWORD`) و `secret.key` همراه دیتابیس نسخهٔ پشتیبان بگیرید.**
- روی **HTTPS** سرو کنید و برنامه را روی `127.0.0.1` پشت پروکسی معکوس نگه دارید.
- محافظت CSRF، بازنشانی session هنگام تغییر رمز، بررسی مالکیت، بن IP، محدودیت ثبت‌نام و
  انقضای کلید API از پیش ساخته شده‌اند.
- برای آزمایش ایمیل و تلگرام: `python check_services.py you@example.com`.

## آزمایش

```bash
pip install pytest
python -m pytest tests
```

## مجوز

این پروژه تحت [مجوز MIT](LICENSE) منتشر شده است.
