#!/usr/bin/env python3
"""
Iran-Post-Tracker — v2.0.0
Single-file Flask app to track Iran Post parcels.

Run:
    python app.py

Env vars:
    HOST             bind address (default 127.0.0.1)
    PORT             bind port    (default 5000)
    DB_PATH          SQLite file  (default ./tracker.db)
    SECRET_KEY       Flask session signing key (default: random each boot)
    CAPTCHA_TIMEOUT  seconds the manual captcha box waits (default 300)
    AUTO_CAPTCHA     "1" to auto-solve the SVG captcha (default 1);
                     "0" to always require manual entry
    HOURLY_DISABLED  "1" to disable the hourly re-track cron (default 0)
"""
import sys, atexit, hashlib, json, os, re, secrets, sqlite3, threading, time, traceback
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from urllib.parse import urljoin

import requests
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from bs4 import BeautifulSoup
from flask import (Flask, abort, g, jsonify, redirect, render_template, request,
                   send_from_directory, session, url_for)
from jinja2 import FunctionLoader
from markupsafe import Markup, escape
from werkzeug.security import check_password_hash, generate_password_hash

from modules import dbcrypt, envfile
envfile.load()
sqlite3 = dbcrypt.driver(sqlite3)

ENV = os.environ.get
SITE = "https://tracking.post.ir"
TRACK_URL, SEARCH_URL = SITE + "/New?id={}", SITE + "/New"
HERE = Path(__file__).resolve().parent
DB_PATH = Path(ENV("DB_PATH", HERE / "tracker.db"))
CAPTCHA_DIR = Path(ENV("CAPTCHA_DIR", HERE / "captchas"))
SOLVED_DIR = Path(ENV("SOLVED_DIR", CAPTCHA_DIR / "solved"))
COURIER_DIR = Path(ENV("COURIER_DIR", HERE / "couriers"))
DEBUG_DIR = Path(ENV("DEBUG_DIR", HERE / "debug"))
for d in (CAPTCHA_DIR, SOLVED_DIR, COURIER_DIR, DEBUG_DIR):
    d.mkdir(parents=True, exist_ok=True)

HOST, PORT = ENV("HOST", "127.0.0.1"), int(ENV("PORT", "5000"))
CAPTCHA_TIMEOUT = int(ENV("CAPTCHA_TIMEOUT", "300"))
SOLVED_DAYS = int(ENV("SOLVED_RETENTION_DAYS", "7"))
DEBUG_KEEP = int(ENV("DEBUG_KEEP_FILES", "20"))
AUTO_CAPTCHA = ENV("AUTO_CAPTCHA", "1") == "1"
HOURLY_DISABLED = ENV("HOURLY_DISABLED", "0") == "1"
TIMEOUT = (12, 25)
TZ = timezone.utc  # stored in UTC; pages convert per user
VERSION, STARTED = "2.0.0", datetime.now(TZ)
ADMINS = ("owner", "admin")
EXPIRED, DELIVERED = "expired", "delivered"
EV = "CAST(seq AS INTEGER) DESC, id DESC"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/124.0.0.0 Mobile Safari/537.36",
    "Accept-Language": "fa-IR,fa;q=0.9,en;q=0.6",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}
FA = str.maketrans({"ي": "ی", "ك": "ک", "\u200c": " "})
norm = lambda s: re.sub(r"\s+", " ", (s or "").translate(FA)).strip()
DONE_PAT = [norm(p) for p in ("تحویل گیرنده گردیده", "تحویل به گیرنده", "تحویل داده شد", "تحویل گردید", "تحویل شد", "مرسوله تحویل")]
OUT_PAT = [norm("تحویل نامه رسان")]
match = lambda d, pats: bool(norm(d)) and any(p in norm(d) for p in pats)
BADGE = {"start": "i", "loading": "i", "captcha": "c", "waiting_captcha": "w", "submit": "i", "loaded": "s",
         "delivered": "k", "out_for_delivery": "v", "expired": "m", "end": "i", "error": "d",
         "timeout": "d", "captcha_wrong": "d", "hourly": "c", "invalid": "d"}

app = Flask(__name__)
app.config.update(
    JSON_AS_ASCII=False,
    SECRET_KEY=ENV("SECRET_KEY") or secrets.token_hex(32),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
)
app.jinja_env.autoescape = True
app.jinja_env.loader = FunctionLoader(lambda n: (HERE / "templates" / f"{n}.html").read_text(encoding="utf-8"))
app.jinja_env.globals["RC"] = {"owner": "w", "admin": "v"}

ts = lambda: datetime.now(TZ).isoformat(timespec="seconds")
sha = lambda s: hashlib.sha256(s.encode()).hexdigest()


def _load_parts(*parts):
    for part in parts:
        f = Path(__file__).resolve().parent / "core" / f"{part}.py"
        exec(compile(f.read_text(encoding="utf-8"), str(f), "exec"), globals())

_load_parts('database', 'auth', 'parsing', 'tracking', 'schedule', 'errors', 'accounts', 'parcels', 'admin', 'api', 'docs', 'startup')

import features
features.register(sys.modules[__name__])

if __name__ == "__main__":
    bootstrap()
    app.run(host=HOST, port=PORT, debug=False, threaded=True, use_reloader=False)
