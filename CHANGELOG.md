# Changelog

## 4.5.0
- STORE_DATA_INSIDE chooses where data is kept
- requirements.txt: added the mandatory `sqlcipher3` binding (imported by the DB driver but previously missing) and removed a duplicate `telethon` entry
- Removed the one-off `fix.sh` Termux bidi patch script
- README: rewritten to be GitHub-friendly and bilingual (English + Persian), documenting every part (app, core/, modules/, bot/, templates/, static/, tests/) with a full project-structure table
- Docs now target a normal Linux server (apt + venv + systemd + nginx) instead of Termux

## 4.4.0
- All files stay in the project folder; fixed 429 self-ban and sign-out on restart

## 4.3.0
- Site starts the bot and reads its username; proxy manager with ping and failover

## 4.2.0
- Reads settings from .env

## 4.1.0
- Optional database password (SQLCipher)

## 4.0.0
- Forgot/reset pages, code limits, settings and log pages, UTC with user zones, image code, pop-up confirms, live status

## 3.3.0
- Ready-to-run build from v29, no upgrade step; fixed one faulty test

## 3.2.0
- Proxy support, encrypted bot tokens, page snippets moved to templates

## 3.1.0
- Security fixes, lasting login and signup counters, check_services.py

## 3.0.0
- Final tests and separate site, bot and overview READMEs

## 2.7.0
- Commands on own bots, @username setup, owner alerts, per-code buttons, command help, Telegram link by email

## 2.6.0
- CSRF tokens, lasting IP bans, API keys for every user, new APIs and docs
- Password change signs out other sessions; captcha ownership check; guest parcel limit

## 2.5.0
- Fuller account page; history for email and Telegram, filters, clearing; more pages moved to templates/

## 2.4.0
- app.py split into core/; more tests

## 2.3.0
- Warnings and bans, email confirmation, personal bot tokens

## 2.2.0
- Guests, IP and signup bans, API key expiry, email, Telegram bot

## 2.1.0
- HTML, CSS, JS split into files
- Top-left user menu, account page, notification history
- Login by username, email or phone; login ban; origin check
- Fixed rate limiter crash; reset link no longer shown in the browser
