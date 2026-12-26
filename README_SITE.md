# Site

## Features
Accounts and roles, guests (7 days), notification history, warnings and bans, IP bans, API keys, email, Telegram linking.

## Settings (environment variables)
| Name | Use |
|---|---|
| HOST, PORT, DB_PATH | Address and database |
| SECRET_KEY | Keeps sessions after restart; set a long random value |
| BOT_SECRET, BOT_USERNAME | Telegram link (secret: 16+ characters) |
| SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS, SMTP_FROM | Email from your domain |
| PUBLIC_URL | Address used in email links |

Without SMTP_HOST, emails are printed in the console.

## Pages
/account, /notifications, /guest, /telegram, /mybot, /admin, /admin/moderation, /docs, /docs/more

## Layout
app.py (setup), core/ (original features, one shared namespace), modules/ (new features), templates/, static/, tests/

## Before going public
Use HTTPS, configure ProxyFix behind a proxy, and back up the database. Run `python check_services.py you@example.com` to try email and Telegram.

## Proxy and tokens (set when ready)
- PROXY_URL=socks5://user:pass@host:port (or http://) is used for email and the site's Telegram messages. Iran Post requests don't use it.
- Bot tokens are encrypted with TOKEN_KEY or the generated secret.key. Back up that file with the database.
- On a Linux server, install build tools first: `sudo apt install build-essential libsqlcipher-dev`. If `pip` cannot build `cryptography` / `sqlcipher3` from source, use the prebuilt wheels (`pip install cryptography sqlcipher3-binary`).

## Encrypting an existing database
    sudo apt install libsqlcipher0 libsqlcipher-dev
    pip install sqlcipher3   # or, if the build fails: pip install sqlcipher3-binary
    export DB_PASSWORD="a long password"
    python encrypt_db.py tracker.db tracker.enc.db
Back up first, then rename tracker.enc.db to tracker.db (remove old tracker.db-wal and -shm with the app stopped). Set DB_PASSWORD each time you start. A lost password cannot be recovered. Logs and captcha files are not encrypted.
