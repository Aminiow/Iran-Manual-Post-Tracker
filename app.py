#!/usr/bin/env python3
"""
Iran-Manual-Post-Tracker — Multi-User Edition (v1.16).

A self-hosted, multi-user Iran Post parcel tracking dashboard.

Overview
--------
- Users register with username + password + full name + email/phone.
- Passwords are hashed with Werkzeug PBKDF2 — never stored in clear, never
  readable by admins or the owner.
- Each user gets a personal API key (shown once, stored as sha256).
- Roles: owner (first user), admin (promoted by owner), user.
- Full data isolation: parcels, events, runs and logs are owned by a user_id.
- Logs page and debug dumps are restricted to owner/admin.
- Real-time username availability check on registration.

Security posture
----------------
- Session cookie (HttpOnly, SameSite=Lax, signed) for the dashboard.
- Bearer API key for programmatic access (also accepts session cookie).
- HOST defaults to 127.0.0.1 — LAN exposure requires login everywhere.
- Solved CAPTCHA images and debug dumps are pruned by retention limits.

Process model
-------------
Run as a single process:

    python app.py

`BackgroundScheduler` starts only from `bootstrap()`, and run state
(STATE_LOCK, RUNS, ACTIVE, CAPTCHA_EVENTS, CAPTCHA_CODES) is process-local.
Do NOT run across multiple worker processes.

License: MIT. Personal use only. Not affiliated with Iran Post.
"""

from __future__ import annotations

import atexit
import hashlib
import os
import re
import secrets
import sys
import threading
import time
import traceback
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from typing import Any

import requests
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from bs4 import BeautifulSoup
from flask import (Flask, abort, g, jsonify, redirect, render_template,
                   request, send_from_directory, session, url_for)
from jinja2 import DictLoader
from markupsafe import Markup, escape
from werkzeug.security import check_password_hash, generate_password_hash

# ═══════════════════════════════════════════════════════════════════════════
# CONFIG
# ═══════════════════════════════════════════════════════════════════════════

BASE_URL = "https://tracking.post.ir"
TRACK_URL = f"{BASE_URL}/search.aspx?id={{}}"
CAPTCHA_URL = f"{BASE_URL}/search.aspx?captcha=1&t={{}}"

HERE = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("DB_PATH", HERE / "tracker.db"))
CAPTCHA_DIR = Path(os.environ.get("CAPTCHA_DIR", HERE / "captchas"))
SOLVED_DIR = Path(os.environ.get("SOLVED_DIR", CAPTCHA_DIR / "solved"))
COURIER_DIR = Path(os.environ.get("COURIER_DIR", HERE / "couriers"))
DEBUG_DIR = Path(os.environ.get("DEBUG_DIR", HERE / "debug"))

for _d in (CAPTCHA_DIR, SOLVED_DIR, COURIER_DIR, DEBUG_DIR):
    _d.mkdir(parents=True, exist_ok=True)

HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "5000"))
CAPTCHA_TIMEOUT = int(os.environ.get("CAPTCHA_TIMEOUT", "300"))
REQUEST_TIMEOUT = (12, 25)
IRAN_TZ = timezone(timedelta(hours=3, minutes=30), "IRST")

# Retention limits (findings #4 and #5).
SOLVED_RETENTION_DAYS = int(os.environ.get("SOLVED_RETENTION_DAYS", "7"))
DEBUG_KEEP_FILES = int(os.environ.get("DEBUG_KEEP_FILES", "20"))

APP_VERSION = "1.16.0"
APP_START_TIME = datetime.now(IRAN_TZ)

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 "
                   "Chrome/124.0.0.0 Mobile Safari/537.36"),
    "Accept-Language": "fa-IR,fa;q=0.9,en;q=0.6",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

TERMINAL_STEPS = frozenset()
EXPIRED_REASON = "expired"
DELIVERED_REASON = "delivered"

DELIVERED_PATTERNS = [
    "تحویل گیرنده گردیده", "تحویل به گیرنده", "تحویل داده شد",
    "تحویل گردید", "تحویل شد", "مرسوله تحویل",
]
OUT_FOR_DELIVERY_PATTERNS = ["تحویل نامه رسان"]
HEADER_LABELS = {"موقعیت", "ساعت", "شرح", "ردیف"}
EV_ORDER = "CAST(seq AS INTEGER) DESC, id DESC"
_FA_MAP = str.maketrans({"ي": "ی", "ك": "ک", "\u200c": " "})


def norm(s: str) -> str:
    """Normalize Persian text (Arabic ye/kaf, ZWNJ, whitespace)."""
    return re.sub(r"\s+", " ", (s or "").translate(_FA_MAP)).strip()


app = Flask(__name__)
app.config["JSON_AS_ASCII"] = False
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)


# ═══════════════════════════════════════════════════════════════════════════
# DATABASE
# ═══════════════════════════════════════════════════════════════════════════

@contextmanager
def db():
    """Yield a SQLite connection; commit on success, roll back on error."""
    import sqlite3
    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute("PRAGMA cache_size=-8000")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db():
    """Create tables, indexes, and add columns missing from older DBs."""
    with db() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users (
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
        );
        CREATE TABLE IF NOT EXISTS parcels (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            tracking_number TEXT NOT NULL,
            label TEXT,
            created_at TEXT NOT NULL,
            last_checked TEXT, last_success TEXT, last_error TEXT,
            paused INTEGER NOT NULL DEFAULT 0,
            paused_reason TEXT,
            delivered INTEGER NOT NULL DEFAULT 0,
            delivered_at TEXT,
            courier_name TEXT, courier_img TEXT,
            UNIQUE(user_id, tracking_number),
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            parcel_id INTEGER NOT NULL,
            date_str TEXT, time_str TEXT, seq TEXT,
            description TEXT, location TEXT,
            first_seen TEXT NOT NULL,
            UNIQUE(parcel_id,date_str,time_str,description),
            FOREIGN KEY(parcel_id) REFERENCES parcels(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            parcel_id INTEGER NOT NULL,
            started_at TEXT NOT NULL, finished_at TEXT,
            success INTEGER NOT NULL DEFAULT 0,
            error TEXT, new_events INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY(parcel_id) REFERENCES parcels(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            parcel_id INTEGER,
            timestamp TEXT NOT NULL,
            step TEXT NOT NULL,
            message TEXT NOT NULL,
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE SET NULL
        );
        CREATE INDEX IF NOT EXISTS idx_events_parcel ON events(parcel_id);
        CREATE INDEX IF NOT EXISTS idx_runs_parcel   ON runs(parcel_id, id DESC);
        CREATE INDEX IF NOT EXISTS idx_logs_user     ON logs(user_id, id DESC);
        CREATE INDEX IF NOT EXISTS idx_logs_recent   ON logs(id DESC);
        CREATE INDEX IF NOT EXISTS idx_parcels_user  ON parcels(user_id, id DESC);
        """)

        # Backfill: add user_id columns if an old single-user DB exists.
        pcols = {r[1] for r in c.execute("PRAGMA table_info(parcels)")}
        if "user_id" not in pcols:
            c.execute("ALTER TABLE parcels ADD COLUMN user_id INTEGER")
        lcols = {r[1] for r in c.execute("PRAGMA table_info(logs)")}
        if "user_id" not in lcols:
            c.execute("ALTER TABLE logs ADD COLUMN user_id INTEGER")


def now_iso() -> str:
    return datetime.now(IRAN_TZ).isoformat(timespec="seconds")


def _sha256(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


# ═══════════════════════════════════════════════════════════════════════════
# AUTH HELPERS
# ═══════════════════════════════════════════════════════════════════════════

def hash_password(pw: str) -> str:
    """Werkzeug PBKDF2-SHA256 password hash."""
    return generate_password_hash(pw, method="pbkdf2:sha256:600000")


def verify_password(pw: str, pw_hash: str) -> bool:
    try:
        return check_password_hash(pw_hash, pw)
    except Exception:
        return False


def new_api_key() -> str:
    """Generate a new API key: 'ipt_' + 40 url-safe chars."""
    return "ipt_" + secrets.token_urlsafe(30)


def current_user() -> dict | None:
    """Return the logged-in user (cached on flask.g), or None."""
    if hasattr(g, "_user"):
        return g._user
    uid = session.get("uid")
    g._user = None
    if uid:
        with db() as c:
            row = c.execute(
                "SELECT id,username,full_name,contact,role,active,created_at,last_login "
                "FROM users WHERE id=?", (uid,)).fetchone()
        if row and row["active"]:
            g._user = dict(row)
    return g._user


def api_user() -> dict | None:
    """Resolve the caller from Authorization: Bearer <key> or session."""
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        key = auth.split(" ", 1)[1].strip()
        if key:
            h = _sha256(key)
            with db() as c:
                row = c.execute(
                    "SELECT id,username,full_name,contact,role,active "
                    "FROM users WHERE api_key_hash=?", (h,)).fetchone()
            if row and row["active"]:
                return dict(row)
            return None
    return current_user()


def login_required(fn):
    """Web-route guard: redirect anonymous users to /login."""
    @wraps(fn)
    def wrapper(*a, **kw):
        if not current_user():
            return redirect(url_for("login", next=request.path))
        return fn(*a, **kw)
    return wrapper


def admin_required(fn):
    """Web-route guard: owner or admin only."""
    @wraps(fn)
    def wrapper(*a, **kw):
        u = current_user()
        if not u:
            return redirect(url_for("login", next=request.path))
        if u["role"] not in ("owner", "admin"):
            abort(403)
        return fn(*a, **kw)
    return wrapper


def api_auth_required(fn):
    """API guard: Bearer token OR session; returns 401 on failure."""
    @wraps(fn)
    def wrapper(*a, **kw):
        u = api_user()
        if not u:
            return jsonify(ok=False, error="احراز هویت لازم است."), 401
        g.api_user = u
        return fn(*a, **kw)
    return wrapper


def owns_parcel(parcel_row, user: dict) -> bool:
    """True if user may access the parcel. Admins/owner can view any."""
    if not parcel_row:
        return False
    if user["role"] in ("owner", "admin"):
        return True
    return parcel_row["user_id"] == user["id"]


# ═══════════════════════════════════════════════════════════════════════════
# IN-MEMORY STATE (process-local — see docstring)
# ═══════════════════════════════════════════════════════════════════════════

STATE_LOCK = threading.RLock()


@dataclass
class RunState:
    steps: list[dict] = field(default_factory=list)
    running: bool = True
    done: bool = False


RUNS: dict[int, RunState] = {}
ACTIVE: set[int] = set()
CAPTCHA_EVENTS: dict[int, threading.Event] = {}
CAPTCHA_CODES: dict[int, str] = {}
PARCEL_OWNER: dict[int, int] = {}   # pid -> user_id (for log attribution)


def emit(pid: int, step: str, message: str, data: Any = None):
    """Record a progress step in memory + logs table (user-attributed)."""
    stamp = datetime.now(IRAN_TZ).strftime("%H:%M:%S")
    item = {"step": step, "msg": str(message), "data": data, "t": stamp}
    with STATE_LOCK:
        state = RUNS.setdefault(pid, RunState())
        state.steps.append(item)
        owner = PARCEL_OWNER.get(pid)
    try:
        with db() as c:
            c.execute(
                "INSERT INTO logs(user_id,parcel_id,timestamp,step,message) VALUES(?,?,?,?,?)",
                (owner, pid, now_iso(), step, str(message)[:1000]),
            )
    except Exception:
        app.logger.exception("log_db failed for parcel %s", pid)


def get_state(pid: int) -> dict:
    with STATE_LOCK:
        st = RUNS.get(pid)
        if st is None:
            return {"running": False, "done": True, "steps": []}
        return {"running": st.running, "done": st.done, "steps": list(st.steps)}


def _terminal_reason(steps: list[dict]) -> str | None:
    kinds = {s.get("step") for s in steps}
    for k in ("delivered", "expired", "error", "timeout", "captcha_wrong"):
        if k in kinds:
            return k
    return None


def cleanup_state(pid: int, delay: int = 60):
    def _cleanup():
        time.sleep(delay)
        with STATE_LOCK:
            if pid not in ACTIVE:
                RUNS.pop(pid, None)
                CAPTCHA_EVENTS.pop(pid, None)
                CAPTCHA_CODES.pop(pid, None)
                PARCEL_OWNER.pop(pid, None)
    threading.Thread(target=_cleanup, daemon=True).start()


# ═══════════════════════════════════════════════════════════════════════════
# SCRAPING (unchanged from v1, with minor cleanups)
# ═══════════════════════════════════════════════════════════════════════════

def clean_text(el) -> str:
    return re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()


def _own_text(el) -> str:
    for a in el.find_all("a"):
        a.decompose()
    return clean_text(el)


def has_results(soup) -> bool:
    panel = soup.find(id="pnlResult")
    return bool(panel and panel.select_one(".newrowdata, .newtddata"))


def _walk(nodes) -> tuple[list[dict], list[dict]]:
    events, couriers = [], []
    current_date = None
    for child in nodes:
        classes = child.get("class", [])
        if "newrowdata" in classes:
            cells = [_own_text(x) for x in child.select(".newtddata")]
            if len(cells) >= 4:
                events.append({"date": current_date, "seq": cells[0],
                               "description": cells[1], "location": cells[2], "time": cells[3]})
        elif "moreinfo" in classes and events:
            img = child.find("img", class_="postmanimg")
            name = None
            for d in child.find_all("div", class_="text-center"):
                txt = clean_text(d)
                if txt and not d.find("img"):
                    name = txt
                    break
            if name:
                couriers.append({"event_index": len(events) - 1, "name": name,
                                 "img": img.get("src") if img else None})
        elif "newtdheader" in classes:
            nested = child.select(".newtdheader")
            txt = clean_text(nested[0] if nested else child)
            if txt in HEADER_LABELS:
                continue
            current_date = txt
    return events, couriers


def parse_results(html: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    panel = soup.find(id="pnlResult")
    if not panel:
        return {"events": [], "couriers": []}
    for nodes in (panel.find_all(recursive=False),
                  panel.select(".newtdheader, .newrowdata, .moreinfo")):
        events, couriers = _walk(nodes)
        if events:
            break
    for c in couriers:
        if 0 <= c["event_index"] < len(events):
            events[c["event_index"]]["courier_name"] = c["name"]
            events[c["event_index"]]["courier_img"] = c["img"]
    return {"events": events, "couriers": couriers}


def build_form(soup, number: str, code: str) -> dict:
    form = soup.find("form") or soup
    data: dict[str, str] = {}
    search_name, captcha_name, submit = "txtbSearch", "txtCaptcha", None
    for el in form.find_all(["input", "select", "textarea", "button"]):
        name = el.get("name")
        if not name:
            continue
        low = f"{name} {el.get('id') or ''}".lower()
        kind = (el.get("type") or ("submit" if el.name == "button" else "text")).lower()
        if kind in ("submit", "image", "button"):
            if submit is None and "search" in low:
                submit = (name, el.get("value") or "")
            continue
        if kind in ("checkbox", "radio") and not el.has_attr("checked"):
            continue
        if "captcha" in low:
            captcha_name = name
            data[name] = code
        elif "search" in low and kind == "text":
            search_name = name
            data[name] = number
        else:
            data[name] = el.get("value", "") or ""
    data[search_name] = number
    data[captcha_name] = code
    if submit:
        data[submit[0]] = submit[1]
    else:
        data["__EVENTTARGET"] = "btnSearch"
        data["__EVENTARGUMENT"] = ""
    return data


def dump_html(number: str, label: str, html: str) -> str:
    """Save a debug HTML dump, keeping the newest DEBUG_KEEP_FILES files."""
    name = f"{label}_{number[-6:]}_{int(time.time())}.html"
    try:
        (DEBUG_DIR / name).write_text(html, encoding="utf-8")
        for old in sorted(DEBUG_DIR.glob("*.html"), key=lambda p: p.stat().st_mtime)[:-DEBUG_KEEP_FILES]:
            old.unlink(missing_ok=True)
    except OSError:
        pass
    return name


def prune_solved_captchas():
    """Delete solved CAPTCHA images older than SOLVED_RETENTION_DAYS."""
    cutoff = time.time() - SOLVED_RETENTION_DAYS * 86400
    for f in SOLVED_DIR.glob("*"):
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink(missing_ok=True)
        except OSError:
            pass


def server_error(soup) -> str | None:
    for sel in (".alert-danger", ".text-danger", ".field-validation-error",
                ".validation-summary-errors", "#lblError", "#lblMessage"):
        for node in soup.select(sel):
            text = clean_text(node)
            if 3 < len(text) < 500:
                return text
    return None


def is_delivered_event(desc: str) -> bool:
    n = norm(desc)
    return bool(n) and any(norm(p) in n for p in DELIVERED_PATTERNS)


def is_out_for_delivery_event(desc: str) -> bool:
    n = norm(desc)
    return bool(n) and any(norm(p) in n for p in OUT_FOR_DELIVERY_PATTERNS)


def request_page(session, url, **kwargs):
    r = session.get(url, timeout=REQUEST_TIMEOUT, **kwargs)
    r.raise_for_status()
    return r


def download_courier_img(session, url_path: str, number: str) -> str | None:
    if not url_path:
        return None
    abs_url = url_path if url_path.startswith("http") else BASE_URL.rstrip("/") + url_path
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", number)[:24]
    h = hashlib.md5(url_path.encode()).hexdigest()[:8]
    filename = f"courier_{safe}_{h}.jpg"
    dest = COURIER_DIR / filename
    if dest.exists() and dest.stat().st_size > 100:
        return filename
    try:
        r = session.get(abs_url, timeout=REQUEST_TIMEOUT, headers={"Referer": BASE_URL})
        if r.ok and len(r.content) > 100:
            dest.write_bytes(r.content)
            return filename
    except requests.RequestException:
        pass
    return None


def _settle_captcha(path: Path, code: str | None):
    try:
        if code and path.exists():
            path.replace(SOLVED_DIR / f"{path.stem}_{code}{path.suffix}")
        else:
            path.unlink(missing_ok=True)
    except OSError:
        pass


def track_parcel(pid: int, number: str) -> dict | None:
    session = requests.Session()
    session.headers.update(HEADERS)
    url = TRACK_URL.format(number)
    emit(pid, "loading", "در حال بارگذاری صفحه رهگیری...")
    try:
        response = request_page(session, url)
    except requests.RequestException as exc:
        emit(pid, "error", f"خطا در دریافت صفحه رهگیری: {exc}")
        return None

    soup = BeautifulSoup(response.text, "html.parser")
    if has_results(soup):
        emit(pid, "loaded", "نتایج مستقیماً از صفحه دریافت شد")
        return _finalize(pid, session, number, response.text)

    emit(pid, "captcha", "در حال دریافت تصویر کد امنیتی...")
    try:
        captcha_response = request_page(
            session, CAPTCHA_URL.format(int(time.time() * 1000)),
            headers={"Referer": url},
        )
    except requests.RequestException as exc:
        emit(pid, "error", f"خطا در دریافت تصویر کپچا: {exc}")
        return None

    if len(captcha_response.content) < 50:
        emit(pid, "error", "پاسخ سرور برای تصویر کپچا معتبر نیست.")
        return None

    filename = f"captcha_{pid}_{int(time.time() * 1000)}.png"
    captcha_path = CAPTCHA_DIR / filename
    try:
        captcha_path.write_bytes(captcha_response.content)
    except OSError as exc:
        emit(pid, "error", f"خطا در ذخیره تصویر کپچا: {exc}")
        return None

    solved_code = None
    try:
        captcha_event = threading.Event()
        with STATE_LOCK:
            CAPTCHA_EVENTS[pid] = captcha_event
            CAPTCHA_CODES.pop(pid, None)
        emit(pid, "waiting_captcha", "لطفاً کد امنیتی تصویر را وارد کنید.",
             {"orig": filename, "timeout": CAPTCHA_TIMEOUT,
              "expires": (datetime.now(IRAN_TZ) + timedelta(seconds=CAPTCHA_TIMEOUT)).isoformat()})

        if not captcha_event.wait(CAPTCHA_TIMEOUT):
            with STATE_LOCK:
                CAPTCHA_EVENTS.pop(pid, None)
                CAPTCHA_CODES.pop(pid, None)
            emit(pid, "timeout", "مهلت وارد کردن کد امنیتی به پایان رسید.")
            return None

        with STATE_LOCK:
            code = CAPTCHA_CODES.pop(pid, None)
            CAPTCHA_EVENTS.pop(pid, None)
        if not code:
            emit(pid, "timeout", "کد امنیتی دریافت نشد.")
            return None

        emit(pid, "submit", "کد امنیتی دریافت شد؛ در حال ارسال به سرور پست...")
        form = build_form(soup, number, code)
        try:
            posted = session.post(url, data=form, timeout=REQUEST_TIMEOUT,
                                  headers={"Referer": url, "Origin": BASE_URL})
            posted.raise_for_status()
        except requests.RequestException as exc:
            emit(pid, "error", f"خطا در ارسال اطلاعات به سرور پست: {exc}")
            return None

        result_soup = BeautifulSoup(posted.text, "html.parser")
        if has_results(result_soup):
            solved_code = code
            emit(pid, "loaded", "رهگیری با موفقیت انجام شد.")
            return _finalize(pid, session, number, posted.text)

        page_text = result_soup.get_text(" ", strip=True)
        if "شش ماه" in page_text or re.search(r"\b1002\b", page_text):
            emit(pid, "expired", "اطلاعات این مرسوله به دلیل گذشت بیش از شش ماه در دسترس نیست.")
            return None

        dump = dump_html(number, "no_result", posted.text)
        error = server_error(result_soup)
        emit(pid, "captcha_wrong",
             (f"خطای سرور: {error}" if error else
              "نتیجه‌ای دریافت نشد (کد اشتباه یا تغییر ساختار صفحه).")
             + f" [debug/{dump}]")
        return None
    finally:
        _settle_captcha(captcha_path, solved_code)


def _finalize(pid: int, session, number: str, html: str) -> dict:
    parsed = parse_results(html)
    events = parsed["events"]
    delivered = out_for_delivery = False
    courier_name = courier_img = None
    if events:
        newest = max(events, key=lambda e: int(e["seq"]) if str(e.get("seq", "")).isdigit() else -1)
        desc = newest.get("description", "")
        delivered = is_delivered_event(desc)
        out_for_delivery = (not delivered) and is_out_for_delivery_event(desc)
        if delivered or out_for_delivery:
            courier_name = newest.get("courier_name")
            if newest.get("courier_img"):
                courier_img = download_courier_img(session, newest["courier_img"], number)
            who = f" — نامه‌رسان: {courier_name}" if courier_name else ""
            if delivered:
                emit(pid, "delivered", "مرسوله تحویل گیرنده شده است" + who)
            else:
                emit(pid, "out_for_delivery", "مرسوله در دست نامه‌رسان است" + who)
    return {"events": events, "delivered": delivered, "out_for_delivery": out_for_delivery,
            "courier_name": courier_name, "courier_img": courier_img}


# ═══════════════════════════════════════════════════════════════════════════
# WORKER
# ═══════════════════════════════════════════════════════════════════════════

def save_events(pid: int, events: list[dict]) -> int:
    inserted = 0
    stamp = now_iso()
    with db() as c:
        for e in events:
            row = c.execute(
                "SELECT id FROM events WHERE parcel_id=? AND seq=? AND time_str=?",
                (pid, e.get("seq"), e.get("time"))).fetchone()
            if row:
                c.execute("UPDATE OR IGNORE events SET date_str=?,description=?,location=? WHERE id=?",
                          (e.get("date"), e.get("description"), e.get("location"), row["id"]))
                continue
            cur = c.execute(
                "INSERT OR IGNORE INTO events"
                "(parcel_id,date_str,time_str,seq,description,location,first_seen) "
                "VALUES(?,?,?,?,?,?,?)",
                (pid, e.get("date"), e.get("time"), e.get("seq"),
                 e.get("description"), e.get("location"), stamp))
            inserted += max(cur.rowcount, 0)
    return inserted


def _begin_run(pid: int, user_id: int) -> bool:
    with STATE_LOCK:
        if pid in ACTIVE:
            return False
        ACTIVE.add(pid)
        RUNS[pid] = RunState()
        PARCEL_OWNER[pid] = user_id
        return True


def _finish_run(pid: int):
    with STATE_LOCK:
        ACTIVE.discard(pid)
        st = RUNS.get(pid)
        if st:
            st.running = False
            st.done = True
        ev = CAPTCHA_EVENTS.pop(pid, None)
        CAPTCHA_CODES.pop(pid, None)
        if ev:
            ev.set()


def _fail_reason(steps: list[dict]) -> str:
    kinds = {s["step"] for s in steps}
    if "expired" in kinds: return EXPIRED_REASON
    if "timeout" in kinds: return "captcha timeout"
    if "captcha_wrong" in kinds: return "wrong captcha"
    return "tracking failed"


def run_tracking(pid: int, number: str, user_id: int):
    if not _begin_run(pid, user_id):
        return
    started = now_iso()
    success, error, count = 0, None, 0
    try:
        emit(pid, "start", "فرآیند رهگیری آغاز شد.")
        result = track_parcel(pid, number)
        finished = now_iso()
        if result is not None:
            count = save_events(pid, result["events"])
            success = 1
            if result["delivered"]:
                with db() as c:
                    c.execute(
                        "UPDATE parcels SET last_checked=?,last_success=?,"
                        "last_error=NULL,paused=1,paused_reason=?,"
                        "delivered=1,delivered_at=?,"
                        "courier_name=?,courier_img=? WHERE id=?",
                        (finished, finished, DELIVERED_REASON, finished,
                         result["courier_name"], result["courier_img"], pid),
                    )
            else:
                with db() as c:
                    c.execute(
                        "UPDATE parcels SET last_checked=?,last_success=?,"
                        "last_error=NULL,paused=0,paused_reason=NULL,"
                        "courier_name=?,courier_img=? WHERE id=?",
                        (finished, finished,
                         result["courier_name"], result["courier_img"], pid),
                    )
        else:
            steps = get_state(pid)["steps"]
            error = _fail_reason(steps)
            with db() as c:
                c.execute(
                    "UPDATE parcels SET last_checked=?,last_error=?,"
                    "paused=1,paused_reason=? WHERE id=?",
                    (finished, error, error, pid),
                )
        with db() as c:
            c.execute(
                "INSERT INTO runs(parcel_id,started_at,finished_at,success,error,new_events) "
                "VALUES(?,?,?,?,?,?)",
                (pid, started, finished, success, error, count),
            )
        if success and result and result["delivered"]:
            emit(pid, "end", f"پایان رهگیری — {count} رویداد جدید؛ مرسوله تحویل شده است.")
        else:
            emit(pid, "end",
                 f"پایان رهگیری — {count} رویداد جدید ثبت شد." if success
                 else f"رهگیری ناموفق — {error}")
    except Exception as exc:
        app.logger.error("Tracking error for parcel %s: %s\n%s",
                         pid, exc, traceback.format_exc())
        error = str(exc)[:300]
        emit(pid, "error", f"خطای داخلی: {error}")
        try:
            with db() as c:
                c.execute(
                    "UPDATE parcels SET last_checked=?,last_error=?,paused=1,paused_reason=? WHERE id=?",
                    (now_iso(), error, "worker exception", pid),
                )
                c.execute(
                    "INSERT INTO runs(parcel_id,started_at,finished_at,success,error,new_events) "
                    "VALUES(?,?,?,?,?,0)",
                    (pid, started, now_iso(), 0, error),
                )
        except Exception:
            app.logger.exception("Could not save failed run")
    finally:
        _finish_run(pid)
        cleanup_state(pid)


def start_tracking(pid: int, number: str, user_id: int):
    threading.Thread(target=run_tracking, args=(pid, number, user_id),
                     daemon=True, name=f"parcel-{pid}").start()


# ═══════════════════════════════════════════════════════════════════════════
# SCHEDULER
# ═══════════════════════════════════════════════════════════════════════════

scheduler = BackgroundScheduler(timezone=IRAN_TZ, daemon=True)


def hourly_job():
    """Start tracking every active parcel; prune old solved CAPTCHAs."""
    app.logger.info("Hourly tracking scheduler started")
    prune_solved_captchas()
    with db() as c:
        rows = c.execute(
            "SELECT id,tracking_number,user_id FROM parcels "
            "WHERE COALESCE(paused,0)=0 "
            "AND COALESCE(paused_reason,'') NOT IN (?, ?)",
            (EXPIRED_REASON, DELIVERED_REASON),
        ).fetchall()
    for row in rows:
        with STATE_LOCK:
            if row["id"] in ACTIVE:
                continue
        if not row["user_id"]:
            continue
        start_tracking(row["id"], row["tracking_number"], row["user_id"])


# ═══════════════════════════════════════════════════════════════════════════
# TEMPLATES
# ═══════════════════════════════════════════════════════════════════════════
#
# The base template keeps the Post.ir theme from v1 and adds:
#   - a user menu (avatar + name + role badge + dropdown)
#   - a login/register page shell
#   - an admin panel shell
#
# All HTML/CSS/JS is embedded via DictLoader so the project stays single-file.

BASE = r'''<!doctype html><html lang="fa" dir="rtl" data-theme="auto"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>{{ title or 'رهگیری مرسولات پستی' }}</title>
<link rel="preconnect" href="https://cdn.jsdelivr.net">
<link href="https://cdn.jsdelivr.net/gh/rastikerdar/vazirmatn@v33.003/Vazirmatn-font-face.css" rel="stylesheet">
<style>
:root{
  --post-navy:#08317d; --post-navy-2:#0b3f9c;
  --post-blue:#0077cc; --post-blue-2:#00aaff;
  --post-yellow:#ffc107; --post-yellow-2:#e0a800;
  --post-red:#dc3545; --post-green:#198754;
  --post-bg:#f0f3f8; --post-bg-2:#e6ecf5;
  --post-card:#ffffff; --post-ink:#0f1f3a; --post-muted:#5b6b85;
  --post-line:#dde5f0;
  --post-shadow:0 1px 3px rgba(8,49,125,.08),0 4px 16px rgba(8,49,125,.06);
  --post-shadow-lg:0 4px 8px rgba(8,49,125,.10),0 12px 40px rgba(8,49,125,.12);
  --post-radius:12px; --post-radius-sm:8px;
  --post-mono:"JetBrains Mono","SF Mono",Menlo,monospace;
}
@media (prefers-color-scheme: dark){
  html[data-theme="auto"]{
    --post-navy:#0d1a33; --post-navy-2:#132347;
    --post-blue:#2b8ce0; --post-blue-2:#4fa6f5;
    --post-bg:#0a1120; --post-bg-2:#101a2e;
    --post-card:#141f36; --post-ink:#e6edf7; --post-muted:#8fa1bd;
    --post-line:#1f2d47;
    --post-shadow:0 1px 3px rgba(0,0,0,.5),0 4px 16px rgba(0,0,0,.4);
    --post-shadow-lg:0 4px 8px rgba(0,0,0,.6),0 12px 40px rgba(0,0,0,.5);
  }
}
html[data-theme="dark"]{
  --post-navy:#0d1a33; --post-navy-2:#132347;
  --post-blue:#2b8ce0; --post-blue-2:#4fa6f5;
  --post-bg:#0a1120; --post-bg-2:#101a2e;
  --post-card:#141f36; --post-ink:#e6edf7; --post-muted:#8fa1bd;
  --post-line:#1f2d47;
  --post-shadow:0 1px 3px rgba(0,0,0,.5),0 4px 16px rgba(0,0,0,.4);
  --post-shadow-lg:0 4px 8px rgba(0,0,0,.6),0 12px 40px rgba(0,0,0,.5);
}
*{box-sizing:border-box}
html,body{margin:0;min-height:100%}
body{
  background:
    radial-gradient(1200px 600px at 100% -10%, color-mix(in srgb, var(--post-blue) 10%, transparent), transparent 60%),
    radial-gradient(900px 500px at -10% 110%, color-mix(in srgb, var(--post-yellow) 8%, transparent), transparent 60%),
    var(--post-bg);
  color:var(--post-ink);
  font-family:"Vazirmatn",system-ui,-apple-system,"Segoe UI",Tahoma,sans-serif;
  -webkit-font-smoothing:antialiased;
}
.container{max-width:1280px;margin-inline:auto;padding:0 16px}
.ltr{direction:ltr;text-align:left;font-family:var(--post-mono)}
.muted{color:var(--post-muted);font-size:.85rem}
.navbar{
  position:sticky;top:0;z-index:100;
  background:linear-gradient(135deg,var(--post-navy),var(--post-navy-2));
  border-bottom:1px solid rgba(255,255,255,.08);
  box-shadow:0 2px 12px rgba(0,0,0,.15);
  padding:10px 0;
}
.navbar .container{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.brand{color:#fff;font-weight:800;font-size:1.1rem;text-decoration:none;display:flex;align-items:center;gap:10px}
.brand-logo{background:var(--post-yellow);color:var(--post-navy);width:38px;height:38px;border-radius:10px;display:grid;place-items:center;font-size:1.2rem;box-shadow:0 2px 8px rgba(255,193,7,.35)}
.brand small{display:block;font-weight:400;font-size:.7rem;opacity:.75}
.nav-actions{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.usermenu{position:relative}
.usermenu summary{
  list-style:none;cursor:pointer;color:#fff;display:flex;align-items:center;gap:8px;
  padding:6px 10px;border-radius:10px;background:rgba(255,255,255,.1);
}
.usermenu summary::-webkit-details-marker{display:none}
.usermenu .avatar{width:28px;height:28px;border-radius:50%;background:var(--post-yellow);color:var(--post-navy);display:grid;place-items:center;font-weight:800;font-size:.85rem}
.usermenu .role{font-size:.65rem;padding:.15rem .45rem;border-radius:5px;background:rgba(255,255,255,.2)}
.usermenu .role.owner{background:#f59e0b;color:#1f2937}
.usermenu .role.admin{background:#7c3aed}
.usermenu[open] .dropdown{display:block}
.dropdown{display:none;position:absolute;top:100%;inset-inline-start:0;margin-top:6px;min-width:220px;background:var(--post-card);border:1px solid var(--post-line);border-radius:10px;box-shadow:var(--post-shadow-lg);padding:6px;z-index:200}
.dropdown a,.dropdown button{display:block;width:100%;text-align:start;padding:8px 12px;color:var(--post-ink);text-decoration:none;border-radius:6px;background:none;border:0;font-family:inherit;font-size:.88rem;cursor:pointer}
.dropdown a:hover,.dropdown button:hover{background:var(--post-bg-2)}
.dropdown hr{border:0;border-top:1px solid var(--post-line);margin:4px 0}
.theme-toggle{background:rgba(255,255,255,.12);color:#fff;border:1px solid rgba(255,255,255,.2);width:38px;height:38px;border-radius:10px;cursor:pointer;display:grid;place-items:center;font-size:1.05rem}
.theme-toggle:hover{background:rgba(255,255,255,.2)}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;border-radius:var(--post-radius-sm);font-weight:600;font-size:.92rem;padding:9px 16px;border:1px solid transparent;cursor:pointer;font-family:inherit;text-decoration:none;transition:transform .08s,background .15s,box-shadow .15s;white-space:nowrap}
.btn:active{transform:scale(.97)}
.btn:disabled{opacity:.55;cursor:not-allowed}
.btn-primary{background:linear-gradient(135deg,var(--post-blue),var(--post-blue-2));color:#fff}
.btn-primary:hover:not(:disabled){filter:brightness(1.08);box-shadow:0 6px 16px rgba(0,119,204,.35)}
.btn-success{background:var(--post-green);color:#fff}
.btn-warning{background:linear-gradient(135deg,var(--post-yellow),var(--post-yellow-2));color:var(--post-navy)}
.btn-outline{background:transparent;color:var(--post-muted);border-color:var(--post-line)}
.btn-outline:hover:not(:disabled){color:var(--post-ink);border-color:var(--post-muted)}
.btn-danger-ghost{background:transparent;color:var(--post-red);border-color:color-mix(in srgb,var(--post-red) 40%,transparent)}
.btn-ghost-light{background:transparent;color:#fff;border:1px solid rgba(255,255,255,.4)}
.btn-ghost-light:hover{background:rgba(255,255,255,.12)}
.btn-sm{padding:6px 12px;font-size:.82rem}
.form-control{width:100%;padding:11px 14px;border-radius:var(--post-radius-sm);border:1px solid var(--post-line);background:var(--post-bg-2);color:var(--post-ink);font-family:inherit;font-size:.95rem}
.form-control:focus{outline:none;border-color:var(--post-blue);background:var(--post-card);box-shadow:0 0 0 4px color-mix(in srgb,var(--post-blue) 18%,transparent)}
label.lbl{display:block;margin-bottom:6px;font-size:.85rem;color:var(--post-muted);font-weight:600}
.card{background:var(--post-card);border:1px solid var(--post-line);border-radius:var(--post-radius);box-shadow:var(--post-shadow);padding:20px}
.card h5,.card h6{margin:0 0 14px;color:var(--post-navy)}
html[data-theme="dark"] .card h5,html[data-theme="dark"] .card h6{color:var(--post-blue-2)}
.badge{display:inline-flex;align-items:center;gap:4px;padding:.28rem .6rem;border-radius:6px;font-weight:700;font-size:.74rem;line-height:1}
.badge-info{background:var(--post-blue);color:#fff}
.badge-success{background:var(--post-green);color:#fff}
.badge-warning{background:var(--post-yellow);color:var(--post-navy)}
.badge-danger{background:var(--post-red);color:#fff}
.badge-muted{background:var(--post-muted);color:#fff}
.badge-delivered{background:linear-gradient(135deg,#16a34a,#22c55e);color:#fff}
.badge-purple{background:#7c3aed;color:#fff}
.badge-cyan{background:#0891b2;color:#fff}
.alert{padding:12px 14px;border-radius:var(--post-radius-sm);border:1px solid transparent;font-size:.88rem;line-height:1.6}
.alert-info{background:color-mix(in srgb,var(--post-blue) 8%,var(--post-card));border-color:color-mix(in srgb,var(--post-blue) 30%,var(--post-line))}
.alert-warning{background:color-mix(in srgb,var(--post-yellow) 12%,var(--post-card));border-color:color-mix(in srgb,var(--post-yellow) 35%,var(--post-line))}
.alert-success{background:color-mix(in srgb,var(--post-green) 10%,var(--post-card));border-color:color-mix(in srgb,var(--post-green) 35%,var(--post-line))}
.alert-danger{background:color-mix(in srgb,var(--post-red) 10%,var(--post-card));border-color:color-mix(in srgb,var(--post-red) 35%,var(--post-line))}
.row{display:grid;gap:16px}
@media(min-width:992px){.row.cols-4-8{grid-template-columns:1fr 2fr}.row.cols-8-4{grid-template-columns:2fr 1fr}}
.flex{display:flex}.flex-between{justify-content:space-between}.flex-wrap{flex-wrap:wrap}
.gap-2{gap:8px}.gap-3{gap:16px}.items-center{align-items:center}
.mt-2{margin-top:8px}.mt-3{margin-top:16px}.mb-2{margin-bottom:8px}.mb-3{margin-bottom:16px}
.w-100{width:100%}
.grid{display:grid;gap:16px;grid-template-columns:repeat(auto-fill,minmax(340px,1fr))}
.num{font-family:var(--post-mono);font-weight:700;direction:ltr;color:var(--post-navy)}
html[data-theme="dark"] .num{color:var(--post-blue-2)}
.actions{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.delivered-hero{display:flex;gap:16px;align-items:center;padding:14px 16px;margin-top:12px;background:color-mix(in srgb,var(--post-green) 8%,var(--post-card));border:1px solid color-mix(in srgb,var(--post-green) 30%,var(--post-line));border-radius:var(--post-radius-sm)}
.delivered-hero.out{background:color-mix(in srgb,var(--post-blue) 9%,var(--post-card));border-color:color-mix(in srgb,var(--post-blue) 35%,var(--post-line))}
.courier-photo{width:72px;height:72px;border-radius:50%;object-fit:cover;border:3px solid var(--post-green);background:var(--post-bg-2);flex-shrink:0}
.courier-photo-placeholder{width:72px;height:72px;border-radius:50%;background:var(--post-bg-2);border:3px solid var(--post-line);display:grid;place-items:center;font-size:1.8rem;color:var(--post-muted);flex-shrink:0}
.delivered-hero .title{font-weight:800;color:var(--post-green);font-size:.95rem;margin-bottom:4px}
.delivered-hero.out .title{color:var(--post-blue)}
.delivered-hero .name{font-weight:700;font-size:1rem}
.delivered-hero .meta{font-size:.78rem;color:var(--post-muted);margin-top:4px}
.expired-hero{padding:12px 14px;margin-top:12px;background:color-mix(in srgb,var(--post-muted) 8%,var(--post-card));border:1px solid var(--post-line);border-radius:var(--post-radius-sm);font-size:.84rem;color:var(--post-muted)}
.captcha-box{border:1px dashed color-mix(in srgb,var(--post-yellow) 50%,var(--post-line));background:color-mix(in srgb,var(--post-yellow) 6%,var(--post-card));border-radius:var(--post-radius-sm);padding:14px;margin-top:12px}
.captcha-box img{max-height:64px;border-radius:6px;display:block;border:1px solid var(--post-line);background:#fff}
.captcha-row{display:flex;gap:8px;margin-top:10px;align-items:center;flex-wrap:wrap}
.captcha-row .form-control{max-width:150px;text-align:center;letter-spacing:.4em;font-family:var(--post-mono);font-weight:800;font-size:1.1rem}
.timer{font-family:var(--post-mono);color:var(--post-red);font-weight:800;font-size:.82rem}
.stepper{display:flex;gap:6px;margin-top:12px;flex-wrap:wrap}
.stepper .dot{flex:1;height:5px;border-radius:3px;background:var(--post-line);transition:background .3s}
.stepper .dot.done{background:var(--post-green)}
.stepper .dot.active{background:linear-gradient(90deg,var(--post-blue),var(--post-blue-2));animation:pulse 1.4s ease infinite}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.55}}
.log{background:#0a1424;color:#cfe0ff;border-radius:var(--post-radius-sm);padding:14px;max-height:320px;overflow:auto;direction:ltr;text-align:left;font:12px/1.7 var(--post-mono);border:1px solid rgba(255,255,255,.06)}
.log .line{display:block;padding:3px 0;border-bottom:1px dashed rgba(255,255,255,.05)}
.log .ts{color:#60a5fa;margin-left:4px}
.spinner{width:14px;height:14px;border:2px solid rgba(255,255,255,.3);border-top-color:#fff;border-radius:50%;animation:spin .8s linear infinite;display:inline-block}
@keyframes spin{to{transform:rotate(360deg)}}
.toast-wrap{position:fixed;bottom:20px;left:20px;display:flex;flex-direction:column;gap:10px;z-index:9999}
.toast{background:var(--post-navy);color:#fff;padding:12px 18px;border-radius:12px;box-shadow:0 12px 40px rgba(0,0,0,.3);max-width:340px;font-size:.9rem}
.toast.ok{background:var(--post-green)}.toast.err{background:var(--post-red)}
.empty{text-align:center;padding:48px 24px}
.empty .icon{font-size:3rem;margin-bottom:10px;opacity:.6}
.table-wrap{overflow:auto;border-radius:var(--post-radius)}
table.tb{width:100%;border-collapse:collapse;font-size:.84rem;background:var(--post-card)}
table.tb thead th{background:var(--post-bg-2);text-align:left;padding:12px;font-weight:700;border-bottom:1px solid var(--post-line)}
table.tb tbody td{padding:10px 12px;border-bottom:1px solid var(--post-line);vertical-align:top}
table.tb tbody tr:hover{background:color-mix(in srgb,var(--post-blue) 4%,transparent)}
table.tb code{background:var(--post-bg-2);padding:2px 6px;border-radius:4px;font-family:var(--post-mono);font-size:.78rem}
a.debug-link{color:#fbbf24;font-family:var(--post-mono);font-size:.78rem;text-decoration:none;border-bottom:1px dashed #fbbf24}
.stat .stat-label{color:var(--post-muted);font-size:.8rem;font-weight:600;margin-bottom:6px}
.stat .stat-value{font-size:1.7rem;font-weight:800;line-height:1.1}
.stat .stat-sub{font-size:.72rem;color:var(--post-muted);margin-top:4px}
.stat.blue .stat-value{color:var(--post-blue)}
.stat.red .stat-value{color:var(--post-red)}
.stat.green .stat-value{color:var(--post-green)}
.stat.gray .stat-value{color:var(--post-muted);font-size:1.15rem}
.page-footer{margin-top:40px;padding:24px 0;border-top:1px solid var(--post-line);text-align:center;color:var(--post-muted);font-size:.8rem}
.page-footer a{color:var(--post-blue);text-decoration:none}
[hidden]{display:none!important}
.day-group{margin-bottom:18px}
.day-head{display:flex;justify-content:space-between;align-items:center;padding:8px 12px;border-radius:var(--post-radius-sm);color:#fff;font-weight:700;font-size:.9rem;background:linear-gradient(135deg,var(--post-navy),var(--post-navy-2))}
.day-head .muted{color:rgba(255,255,255,.75)}
.day-event{display:flex;gap:12px;padding:10px 12px;border-bottom:1px solid var(--post-line)}
.day-event:last-child{border-bottom:0}
.ev-time{font-family:var(--post-mono);color:var(--post-blue);font-weight:700;font-size:.85rem;white-space:nowrap;direction:ltr;min-width:48px}
.ev-body{flex:1;min-width:0}
.ev-body .lbl{display:block;font-size:.75rem;color:var(--post-muted);margin-top:4px}
.modal-backdrop{position:fixed;inset:0;z-index:1000;display:grid;place-items:center;padding:16px;background:rgba(5,12,28,.6);backdrop-filter:blur(4px)}
.modal-card{position:relative;width:100%;max-width:520px;max-height:88vh;overflow:auto;background:var(--post-card);border:1px solid var(--post-line);border-radius:var(--post-radius);box-shadow:var(--post-shadow-lg);padding:22px}
.modal-close{position:absolute;top:10px;left:10px;border:0;background:var(--post-bg-2);color:var(--post-ink);width:32px;height:32px;border-radius:8px;cursor:pointer}
.auth-shell{max-width:420px;margin:60px auto;padding:0 16px}
.auth-card{background:var(--post-card);border:1px solid var(--post-line);border-radius:var(--post-radius);box-shadow:var(--post-shadow-lg);padding:28px}
.auth-card h2{margin:0 0 18px;text-align:center;color:var(--post-navy)}
html[data-theme="dark"] .auth-card h2{color:var(--post-blue-2)}
.auth-card .field{margin-bottom:14px}
.auth-card .hint{font-size:.75rem;color:var(--post-muted);margin-top:4px}
.auth-card .alt{text-align:center;margin-top:16px;font-size:.85rem;color:var(--post-muted)}
.auth-card .alt a{color:var(--post-blue);text-decoration:none}
.username-status{font-size:.75rem;margin-top:4px;min-height:1em}
.username-status.ok{color:var(--post-green)}
.username-status.no{color:var(--post-red)}
.username-status.checking{color:var(--post-muted)}
@media(max-width:640px){.card{padding:16px}.grid{grid-template-columns:1fr}.courier-photo,.courier-photo-placeholder{width:56px;height:56px}}
</style></head><body>
<nav class="navbar"><div class="container">
  <a class="brand" href="/"><span class="brand-logo">📮</span>
    <span>رهگیری مرسولات پستی<small>سامانه شخصی</small></span></a>
  <div class="nav-actions">
    {% if user %}
      {% if user.role in ('owner','admin') %}
        <a class="btn btn-sm btn-ghost-light" href="/admin">⚙️ پنل مدیریت</a>
      {% endif %}
      <details class="usermenu">
        <summary>
          <span class="avatar">{{ user.full_name[:1]|upper }}</span>
          <span>{{ user.full_name }}</span>
          <span class="role {{ user.role }}">{{ user.role }}</span>
        </summary>
        <div class="dropdown">
          <a href="/account">👤 حساب کاربری</a>
          <hr>
          <form method="post" action="/logout" style="margin:0">
            <button type="submit">🚪 خروج</button>
          </form>
        </div>
      </details>
    {% else %}
      <a class="btn btn-sm btn-ghost-light" href="/login">ورود</a>
      <a class="btn btn-sm btn-primary" href="/register">ثبت‌نام</a>
    {% endif %}
    <button class="theme-toggle" id="themeToggle" aria-label="تغییر حالت نمایش">
      <span class="theme-icon-light">☀️</span><span class="theme-icon-dark">🌙</span>
    </button>
  </div>
</div></nav>
<main class="container" style="padding-top:24px;padding-bottom:40px">{% block content %}{% endblock %}</main>
<footer class="page-footer">
  <div>سامانه شخصی رهگیری مرسولات — ساخته‌شده با ❤️ در Termux</div>
</footer>
<div class="toast-wrap" id="toasts"></div>
<script>
(function(){
  const KEY='post-tracker-theme', html=document.documentElement;
  const saved=localStorage.getItem(KEY); if(saved) html.setAttribute('data-theme',saved);
  const btn=document.getElementById('themeToggle');
  btn.addEventListener('click',()=>{
    const cur=html.getAttribute('data-theme'); let next;
    if(cur==='auto'){next=matchMedia('(prefers-color-scheme: dark)').matches?'light':'dark';}
    else{next=cur==='dark'?'light':'dark';}
    html.setAttribute('data-theme',next); localStorage.setItem(KEY,next);
  });
})();
window.toast=(msg,kind='')=>{
  const w=document.getElementById('toasts'); const t=document.createElement('div');
  t.className='toast '+kind; t.textContent=msg; w.appendChild(t);
  setTimeout(()=>{t.style.opacity=0;t.style.transform='translateY(20px)';},3800);
  setTimeout(()=>t.remove(),4200);
};
window.api=async(url,opts={})=>{
  const r=await fetch(url,{credentials:'same-origin',...opts});
  let j={}; try{j=await r.json();}catch{}
  if(!r.ok) throw new Error(j.error||('HTTP '+r.status));
  return j;
};
</script>{% block scripts %}{% endblock %}</body></html>'''

# ── Auth pages ─────────────────────────────────────────────────────────────

LOGIN = r'''{% extends "base" %}{% block content %}
<div class="auth-shell"><div class="auth-card">
  <h2>🔐 ورود</h2>
  {% if error %}<div class="alert alert-danger mb-3">{{ error }}</div>{% endif %}
  <form method="post">
    <div class="field">
      <label class="lbl">نام کاربری</label>
      <input class="form-control ltr" name="username" required autofocus autocomplete="username">
    </div>
    <div class="field">
      <label class="lbl">رمز عبور</label>
      <input class="form-control" type="password" name="password" required autocomplete="current-password">
    </div>
    <button class="btn btn-primary w-100" type="submit">ورود به حساب</button>
  </form>
  <div class="alt">حساب ندارید؟ <a href="/register">ثبت‌نام کنید</a></div>
</div></div>
{% endblock %}'''

REGISTER = r'''{% extends "base" %}{% block content %}
<div class="auth-shell"><div class="auth-card">
  <h2>📝 ثبت‌نام</h2>
  {% if error %}<div class="alert alert-danger mb-3">{{ error }}</div>{% endif %}
  <form method="post" id="regForm">
    <div class="field">
      <label class="lbl">نام کاربری (انگلیسی، ۳ تا ۳۲ کاراکتر)</label>
      <input class="form-control ltr" name="username" id="uname" required minlength="3" maxlength="32"
             pattern="[A-Za-z0-9_]+" autocomplete="username" oninput="checkUsername()">
      <div class="username-status" id="unameStatus"></div>
    </div>
    <div class="field">
      <label class="lbl">نام و نام خانوادگی</label>
      <input class="form-control" name="full_name" required maxlength="100">
    </div>
    <div class="field">
      <label class="lbl">ایمیل یا شماره تلفن</label>
      <input class="form-control ltr" name="contact" required maxlength="120"
             placeholder="you@example.com یا 09xxxxxxxxx">
      <div class="hint">فقط برای تماس؛ در ورود استفاده نمی‌شود.</div>
    </div>
    <div class="field">
      <label class="lbl">رمز عبور (حداقل ۸ کاراکتر)</label>
      <input class="form-control" type="password" name="password" required minlength="8" autocomplete="new-password">
    </div>
    <div class="field">
      <label class="lbl">تکرار رمز عبور</label>
      <input class="form-control" type="password" name="password2" required minlength="8" autocomplete="new-password">
    </div>
    <button class="btn btn-primary w-100" type="submit" id="regBtn">ساخت حساب</button>
  </form>
  <div class="alt">حساب دارید؟ <a href="/login">وارد شوید</a></div>
</div></div>
{% endblock %}
{% block scripts %}<script>
let unameTimer = null;
function checkUsername() {
  const v = document.getElementById('uname').value.trim();
  const el = document.getElementById('unameStatus');
  clearTimeout(unameTimer);
  if (v.length < 3) { el.textContent=''; el.className='username-status'; return; }
  el.textContent='در حال بررسی...'; el.className='username-status checking';
  unameTimer = setTimeout(async () => {
    try {
      const r = await api('/api/username-available?u=' + encodeURIComponent(v));
      if (r.available) { el.textContent='✓ این نام کاربری آزاد است'; el.className='username-status ok'; }
      else { el.textContent='✗ این نام کاربری قبلاً گرفته شده'; el.className='username-status no'; }
    } catch { el.textContent=''; }
  }, 350);
}
document.getElementById('regForm').addEventListener('submit', e => {
  const p1 = e.target.password.value, p2 = e.target.password2.value;
  if (p1 !== p2) { e.preventDefault(); toast('رمزها یکسان نیستند', 'err'); return; }
  const btn = document.getElementById('regBtn'); btn.disabled = true; btn.textContent='در حال ساخت...';
});
</script>{% endblock %}'''

# ── Dashboard (own parcels) ────────────────────────────────────────────────

INDEX = r'''{% extends "base" %}{% block content %}
<div class="row cols-4-8" style="margin-bottom:16px">
  <div>
    <div class="card">
      <h5>➕ افزودن مرسوله جدید</h5>
      <form id="addForm" style="display:grid;gap:12px">
        <div>
          <label class="lbl">شماره مرسوله (۱۳ تا ۲۴ رقم)</label>
          <input class="form-control ltr" name="tracking_number" pattern="[0-9]{13,24}" required inputmode="numeric" placeholder="12345678901234567890">
        </div>
        <div>
          <label class="lbl">برچسب اختیاری</label>
          <input class="form-control" name="label" placeholder="مثلاً: سفارش کتاب">
        </div>
        <button class="btn btn-primary w-100" type="submit">📮 افزودن و رهگیری</button>
      </form>
    </div>
  </div>
  <div>
    <div class="flex flex-between items-center mb-3">
      <h5 style="margin:0">📦 مرسولات شما <span class="muted">({{ parcels|length }})</span></h5>
    </div>
    {% if parcels %}
      <div class="grid">
      {% for p in parcels %}
        {% set expired = (p.paused_reason or '') == 'expired' %}
        {% set delivered = p.delivered or (p.paused_reason or '') == 'delivered' %}
        <div class="card" id="p{{p.id}}">
          <div class="flex flex-between items-start flex-wrap gap-2">
            <div>
              <div class="num">{{p.tracking_number}}</div>
              <div class="flex gap-2 mt-2 flex-wrap">
                {% if p.label %}<span class="badge badge-info">{{p.label}}</span>{% endif %}
                {% if delivered %}<span class="badge badge-delivered">✓ تحویل شد</span>
                  {% if p.delivered_expired %}<span class="badge badge-muted">⏱ منقضی (بیش از ۶ ماه)</span>{% endif %}
                {% elif expired %}<span class="badge badge-muted">⏱ منقضی</span>
                {% elif p.paused %}<span class="badge badge-warning">⏸ متوقف</span>
                {% else %}<span class="badge badge-success">فعال</span>{% endif %}
              </div>
            </div>
            <div class="actions">
              {% if not delivered and not expired %}
                <button class="btn btn-sm btn-primary track" data-id="{{p.id}}">رهگیری</button>
                <a class="btn btn-sm btn-outline" href="/parcel/{{p.id}}">جزئیات</a>
              {% endif %}
              <button class="btn btn-sm btn-danger-ghost delete" data-id="{{p.id}}">حذف</button>
            </div>
          </div>
          {% if delivered %}
            <div class="delivered-hero clickable" data-id="{{p.id}}" title="مشاهده جزئیات تحویل">
              {% if p.courier_img %}<img class="courier-photo" src="/couriers/{{ p.courier_img }}" loading="lazy">
              {% else %}<div class="courier-photo-placeholder">👤</div>{% endif %}
              <div class="info">
                <div class="title">✓ مرسوله تحویل گیرنده شده است</div>
                {% if p.courier_name %}<div class="name">{{ p.courier_name }}</div>{% endif %}
                <div class="meta">تحویل در {{ (p.delivered_at or '—')[:16] }}</div>
              </div>
            </div>
          {% elif expired %}
            <div class="expired-hero">این مرسوله بیش از ۶ ماه پیش ثبت شده و از سامانه پست قابل رهگیری نیست.</div>
          {% else %}
            {% if p.courier_name or p.courier_img %}
            <div class="delivered-hero out">
              {% if p.courier_img %}<img class="courier-photo" src="/couriers/{{ p.courier_img }}" loading="lazy">
              {% else %}<div class="courier-photo-placeholder">👤</div>{% endif %}
              <div class="info">
                <div class="title">🛵 مرسوله در دست نامه‌رسان است</div>
                {% if p.courier_name %}<div class="name">{{ p.courier_name }}</div>{% endif %}
              </div>
            </div>
            {% endif %}
            <div class="alert alert-info mt-3 mb-2" id="status{{p.id}}" hidden></div>
            <div class="stepper" id="stepper{{p.id}}" hidden>
              <div class="dot" data-step="loading"></div>
              <div class="dot" data-step="waiting_captcha"></div>
              <div class="dot" data-step="submit"></div>
              <div class="dot" data-step="end"></div>
            </div>
            <div class="captcha-box" id="cap{{p.id}}" hidden>
              <div class="flex flex-between items-center">
                <span style="font-weight:700;font-size:.85rem">کد امنیتی را وارد کنید</span>
                <span class="timer" id="timer{{p.id}}"></span>
              </div>
              <img id="img{{p.id}}" alt="کد امنیتی">
              <div class="captcha-row">
                <input id="code{{p.id}}" class="form-control" inputmode="numeric" maxlength="4" placeholder="----">
                <button class="btn btn-success submit" data-id="{{p.id}}">تأیید</button>
              </div>
            </div>
          {% endif %}
        </div>
      {% endfor %}
      </div>
    {% else %}
      <div class="card empty"><div class="icon">📭</div>
        <p class="muted">هنوز مرسوله‌ای اضافه نشده است.</p></div>
    {% endif %}
  </div>
</div>
<div class="modal-backdrop" id="dlvModal" hidden>
  <div class="modal-card" role="dialog" aria-modal="true">
    <button class="modal-close" id="dlvClose" aria-label="بستن">✕</button>
    <div id="dlvBody"></div>
  </div>
</div>
{% endblock %}
{% block scripts %}<script>
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
document.getElementById('addForm').addEventListener('submit', async e => {
  e.preventDefault();
  try {
    const j = await api('/api/parcels', {method:'POST', body:new URLSearchParams(new FormData(e.target))});
    toast('مرسوله اضافه شد، در حال رهگیری...', 'ok');
    location.href = '/parcel/' + j.parcel_id;
  } catch (x) { toast(x.message, 'err'); }
});
document.querySelectorAll('.delete').forEach(b => b.onclick = async () => {
  if (!confirm('این مرسوله حذف شود؟')) return;
  try { await api('/api/parcels/' + b.dataset.id, {method:'DELETE'}); toast('حذف شد', 'ok'); location.reload(); }
  catch (e) { toast(e.message, 'err'); }
});
document.querySelectorAll('.track').forEach(b => b.onclick = async () => {
  b.disabled = true; b.innerHTML = '<span class="spinner"></span> شروع';
  try { await api('/api/parcels/' + b.dataset.id + '/track', {method:'POST'}); poll(); }
  catch (e) { toast(e.message, 'err'); b.disabled = false; b.textContent = 'رهگیری'; }
});
document.querySelectorAll('.submit').forEach(b => b.onclick = async () => {
  const id = b.dataset.id;
  const code = document.getElementById('code'+id).value.trim();
  if (!/^\d{4}$/.test(code)) { toast('کد باید چهار رقم باشد', 'err'); return; }
  b.disabled = true;
  try {
    await api('/api/parcels/' + id + '/captcha', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({code})});
    document.getElementById('cap'+id).hidden = true; toast('کد ارسال شد', 'ok');
  } catch (e) { toast(e.message, 'err'); } finally { b.disabled = false; }
});
const modal = document.getElementById('dlvModal'); const modalBody = document.getElementById('dlvBody');
let reloadOnClose = false;
function closeModal() { modal.hidden = true; if (reloadOnClose) location.reload(); }
document.getElementById('dlvClose').onclick = closeModal;
modal.addEventListener('click', e => { if (e.target === modal) closeModal(); });
document.addEventListener('keydown', e => { if (e.key === 'Escape' && !modal.hidden) closeModal(); });
async function openDelivery(id, fresh = false) {
  try {
    const d = await api('/api/parcels/' + id + '/delivery');
    reloadOnClose = fresh;
    const photo = d.courier_img ? `<img class="courier-photo" src="/couriers/${encodeURIComponent(d.courier_img)}">` : `<div class="courier-photo-placeholder">👤</div>`;
    const days = (d.days || []).map(day => `
      <div class="day-group"><div class="day-head"><span>📆 ${esc(day.date)}</span><span class="muted">${day.events.length} رویداد</span></div>
        ${day.events.map(e => `<div class="day-event"><div class="ev-time">${esc(e.time_str || '—')}</div>
          <div class="ev-body"><b>${esc(e.description)}</b>${e.location ? `<span class="lbl">📍 ${esc(e.location)}</span>` : ''}</div></div>`).join('')}
      </div>`).join('');
    modalBody.innerHTML = `
      <div class="delivered-hero" style="margin-top:0">${photo}<div class="info">
        <div class="title">✓ مرسوله تحویل گیرنده شده است</div>
        ${d.courier_name ? `<div class="name">نامه‌رسان: ${esc(d.courier_name)}</div>` : ''}
        <div class="meta">تحویل در ${esc((d.delivered_at || '—').slice(0, 16).replace('T', ' '))}</div>
      </div></div>
      <h6 class="mt-3">📅 تاریخچه رویدادها</h6>${days || '<p class="muted">رویدادی ثبت نشده است.</p>'}`;
    modal.hidden = false;
  } catch (e) { toast(e.message, 'err'); if (fresh) location.reload(); }
}
document.querySelectorAll('.delivered-hero.clickable').forEach(el => el.onclick = () => openDelivery(el.dataset.id));
const STEP_ORDER = ['loading','captcha','waiting_captcha','submit','loaded','end'];
const timers = {}; const active = new Set();
function updateStepper(id, latest) {
  const st = document.getElementById('stepper'+id); if (!st) return;
  st.hidden = false;
  const idx = STEP_ORDER.indexOf(latest);
  st.querySelectorAll('.dot').forEach(d => {
    const i = STEP_ORDER.indexOf(d.dataset.step);
    d.classList.toggle('done', i < idx);
    d.classList.toggle('active', d.dataset.step === latest);
  });
}
async function poll() {
  let all; try { all = await api('/api/active_status'); } catch { return; }
  for (const [id, s] of Object.entries(all)) {
    const box = document.getElementById('status'+id); const cap = document.getElementById('cap'+id);
    const track = document.querySelector(`.track[data-id="${id}"]`);
    if (!box) continue;
    if (s.done) {
      if (!active.has(id)) continue;
      active.delete(id); box.hidden = true; if (cap) cap.hidden = true;
      if (timers[id]) { clearInterval(timers[id]); delete timers[id]; }
      if (s.terminal === 'delivered') await openDelivery(id, true);
      else if (s.terminal) { toast(s.latest_msg || 'رهگیری ناموفق بود.', 'err'); setTimeout(() => location.reload(), 2500); }
      else { toast('رهگیری انجام شد', 'ok'); setTimeout(() => location.reload(), 800); }
      continue;
    }
    active.add(id); box.hidden = false;
    box.className = 'alert mt-3 mb-2 ' + (s.latest_step === 'waiting_captcha' ? 'alert-warning' : 'alert-info');
    box.textContent = s.latest_msg || 'در حال انجام...';
    updateStepper(id, s.latest_step); if (track) track.disabled = true;
    if (s.latest_step === 'waiting_captcha' && s.captcha_orig && cap) {
      cap.hidden = false;
      const img = document.getElementById('img'+id); const src = '/captchas/' + encodeURIComponent(s.captcha_orig);
      if (img.getAttribute('src') !== src) img.src = src;
      if (!timers[id] && s.captcha_expires) {
        const end = new Date(s.captcha_expires).getTime();
        timers[id] = setInterval(() => {
          const left = Math.max(0, Math.floor((end - Date.now())/1000));
          const tm = document.getElementById('timer'+id);
          if (tm) tm.textContent = left ? left + ' ثانیه' : 'منقضی';
          if (!left) { clearInterval(timers[id]); delete timers[id]; }
        }, 500);
      }
    } else if (s.latest_step !== 'submit' && cap) cap.hidden = true;
  }
}
let pollTimer = setInterval(poll, 1200);
document.addEventListener('visibilitychange', () => {
  if (document.hidden) { clearInterval(pollTimer); pollTimer = null; }
  else if (!pollTimer) { pollTimer = setInterval(poll, 1200); poll(); }
});
poll();
</script>{% endblock %}'''

# ── Parcel detail ──────────────────────────────────────────────────────────

DETAIL = r'''{% extends "base" %}{% block content %}
{% set expired = (p.paused_reason or '') == 'expired' %}
<div class="flex flex-between items-center mb-3 flex-wrap gap-2">
  <div class="flex items-center gap-2 flex-wrap">
    <a class="btn btn-sm btn-outline" href="/">→ بازگشت</a>
    <b class="num">{{p.tracking_number}}</b>
    {% if p.label %}<span class="badge badge-info">{{p.label}}</span>{% endif %}
    {% if expired %}<span class="badge badge-muted">⏱ منقضی</span>
    {% elif p.paused %}<span class="badge badge-warning">⏸ متوقف</span>
    {% else %}<span class="badge badge-success">فعال</span>{% endif %}
  </div>
  {% if not expired %}<button id="track" class="btn btn-primary">🔄 رهگیری الآن</button>{% endif %}
</div>
{% if expired %}
<div class="card mb-3"><div class="expired-hero" style="margin-top:0">
  ⚠️ اطلاعات این مرسوله به دلیل گذشت بیش از شش ماه از سامانه پست قابل رهگیری نیست.
</div></div>
{% endif %}
<div class="row cols-8-4">
  <div>
    <div class="card">
      {% if expired %}
        <div id="logs" class="log">{% for l in last_logs %}<span class="line"><span class="ts">[{{l.timestamp[11:19]}}]</span> {{l.message}}</span>{% endfor %}</div>
      {% else %}
        <div id="banner" class="alert alert-info">آماده</div>
        <div class="stepper" id="stepper">
          <div class="dot" data-step="loading"></div><div class="dot" data-step="waiting_captcha"></div>
          <div class="dot" data-step="submit"></div><div class="dot" data-step="end"></div>
        </div>
        <div class="captcha-box" id="captcha" hidden>
          <div class="flex flex-between items-center"><h6 style="margin:0">کد امنیتی را وارد کنید</h6>
            <span class="timer" id="timer"></span></div>
          <img id="captchaImg" alt="کد امنیتی" style="margin-top:8px">
          <div class="captcha-row"><input id="captchaCode" class="form-control" maxlength="4" inputmode="numeric" placeholder="----">
            <button id="captchaSubmit" class="btn btn-success">تأیید</button></div>
        </div>
        <div id="logs" class="log mt-3" {% if not last_logs %}hidden{% endif %}>
          {% for l in last_logs %}<span class="line"><span class="ts">[{{l.timestamp[11:19]}}]</span> {{l.message}}</span>{% endfor %}
        </div>
      {% endif %}
    </div>
    <div class="card mt-3">
      <h6>📅 تاریخچه رویدادها <span class="muted">({{events|length}})</span></h6>
      {% for d in days %}
        <div class="day-group"><div class="day-head"><span>📆 {{ d.date }}</span><span class="muted">{{ d.events|length }} رویداد</span></div>
          {% for e in d.events %}
            <div class="day-event"><div class="ev-time">{{ e.time_str or '—' }}</div>
              <div class="ev-body"><b>{{ e.description }}</b>{% if e.location %}<span class="lbl">📍 {{ e.location }}</span>{% endif %}</div></div>
          {% endfor %}
        </div>
      {% else %}<p class="muted">رویدادی ثبت نشده است.</p>{% endfor %}
    </div>
  </div>
  <div>
    <div class="card"><h6>ℹ️ اطلاعات مرسوله</h6>
      <div class="muted" style="line-height:2.1">
        آخرین بررسی: <b>{{p.last_checked or '—'}}</b><br>
        آخرین موفقیت: <b>{{p.last_success or '—'}}</b><br>
        وضعیت توقف: <b>{{p.paused_reason or 'خیر'}}</b>
      </div>
    </div>
    <div class="card mt-3"><h6>📊 تاریخچه بررسی‌ها</h6>
      {% for r in runs %}
        <div class="flex flex-between muted" style="padding:6px 0;border-bottom:1px solid var(--post-line)">
          <span>{{r.started_at[:16]}}</span>
          <span class="badge {% if r.success %}badge-success{% else %}badge-muted{% endif %}">+{{r.new_events}}</span>
        </div>
      {% else %}<span class="muted">—</span>{% endfor %}
    </div>
    <form method="post" action="/parcel/{{p.id}}/delete" onsubmit="return confirm('حذف کامل مرسوله؟')">
      <button class="btn btn-danger-ghost w-100">🗑 حذف مرسوله</button>
    </form>
  </div>
</div>
{% endblock %}
{% block scripts %}{% if not expired %}<script>
const PID = {{p.id}};
const banner=document.getElementById('banner'), logs=document.getElementById('logs'), cap=document.getElementById('captcha');
const capImg=document.getElementById('captchaImg'), code=document.getElementById('captchaCode');
const track=document.getElementById('track'), submitBtn=document.getElementById('captchaSubmit'), stepper=document.getElementById('stepper');
const STEP_ORDER=['loading','captcha','waiting_captcha','submit','loaded','end'];
let seen=0, timer=null, capSrc='', captchaEnd=0;
function addLine(s){
  logs.hidden=false; const d=document.createElement('span'); d.className='line';
  const ts=document.createElement('span'); ts.className='ts'; ts.textContent=`[${s.t||''}]`;
  d.append(ts,' '+(s.msg||'')); logs.appendChild(d); logs.scrollTop=logs.scrollHeight;
  banner.textContent=s.msg||''; banner.className='alert alert-info'; updateStepper(s.step);
}
function updateStepper(step){
  const idx=STEP_ORDER.indexOf(step);
  stepper.querySelectorAll('.dot').forEach(d=>{const i=STEP_ORDER.indexOf(d.dataset.step);
    d.classList.toggle('done',i<idx); d.classList.toggle('active',d.dataset.step===step);});
}
async function poll(){
  try{
    const d=await api('/api/status/'+PID);
    for(const s of (d.steps||[]).slice(seen)) addLine(s); seen=(d.steps||[]).length;
    if(d.steps?.length){
      const last=d.steps[d.steps.length-1];
      if(last.step==='waiting_captcha' && last.data?.orig){
        const src='/captchas/'+encodeURIComponent(last.data.orig);
        if(src!==capSrc){capImg.src=src;capSrc=src;code.value='';}
        cap.hidden=false; captchaEnd=new Date(last.data.expires).getTime();
        if(!timer) timer=setInterval(tickTimer,500);
      } else if(last.step==='submit'){cap.hidden=true;if(timer){clearInterval(timer);timer=null;}banner.className='alert alert-success';}
      else cap.hidden=true;
      if(['error','expired','captcha_wrong','timeout'].includes(last.step)) banner.className='alert alert-danger';
    }
    if(d.done && !d.running){
      if(timer){clearInterval(timer);timer=null;}
      if(track){track.disabled=false;track.textContent='🔄 رهگیری الآن';}
      cap.hidden=true;
      const ks=new Set((d.steps||[]).map(x=>x.step));
      if(ks.has('delivered')) setTimeout(()=>location.href='/?delivered='+PID,1000);
      else if(ks.has('expired')||ks.has('out_for_delivery')) setTimeout(()=>location.reload(),1200);
    }
  }catch{}
}
function tickTimer(){
  const left=Math.max(0,Math.floor((captchaEnd-Date.now())/1000));
  const tm=document.getElementById('timer'); if(tm) tm.textContent=left?left+' ثانیه':'منقضی';
  if(!left&&timer){clearInterval(timer);timer=null;}
}
if(track) track.onclick=async()=>{
  if(timer){clearInterval(timer);timer=null;}
  logs.replaceChildren(); seen=0; cap.hidden=true;
  banner.textContent='در حال شروع...'; banner.className='alert alert-info';
  track.disabled=true; track.innerHTML='<span class="spinner"></span> در حال اجرا';
  try{
    await api('/api/parcels/'+PID+'/track',{method:'POST'});
    const t=setInterval(poll,700); setTimeout(()=>clearInterval(t),1000*60*20); poll();
  }catch(e){toast(e.message,'err');track.disabled=false;track.textContent='🔄 رهگیری الآن';}
};
submitBtn.onclick=async()=>{
  const v=code.value.trim(); if(!/^\d{4}$/.test(v)){toast('کد باید چهار رقم باشد','err');return;}
  submitBtn.disabled=true;
  try{
    await api('/api/parcels/'+PID+'/captcha',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({code:v})});
    cap.hidden=true; banner.textContent='کد دریافت شد؛ در حال ارسال...'; banner.className='alert alert-info';
    if(timer){clearInterval(timer);timer=null;}
  }catch(e){toast(e.message,'err');}finally{submitBtn.disabled=false;}
};
(async()=>{
  const d=await api('/api/status/'+PID);
  if(d.running){
    logs.replaceChildren(); logs.hidden=false;
    if(track){track.disabled=true;track.innerHTML='<span class="spinner"></span> در حال اجرا';}
    const t=setInterval(poll,700); setTimeout(()=>clearInterval(t),1000*60*20); poll();
  } else seen=d.steps?.length||0;
})();
</script>{% endif %}{% endblock %}'''

# ── Account / profile ──────────────────────────────────────────────────────

ACCOUNT = r'''{% extends "base" %}{% block content %}
<div class="auth-shell"><div class="auth-card">
  <h2>👤 حساب کاربری</h2>
  {% if saved %}<div class="alert alert-success mb-3">تغییرات ذخیره شد.</div>{% endif %}
  {% if error %}<div class="alert alert-danger mb-3">{{ error }}</div>{% endif %}
  <form method="post">
    <div class="field">
      <label class="lbl">نام کاربری</label>
      <input class="form-control ltr" value="{{ user.username }}" disabled>
    </div>
    <div class="field">
      <label class="lbl">نام و نام خانوادگی</label>
      <input class="form-control" name="full_name" value="{{ user.full_name }}" required maxlength="100">
    </div>
    <div class="field">
      <label class="lbl">ایمیل یا شماره تلفن</label>
      <input class="form-control ltr" name="contact" value="{{ user.contact }}" required maxlength="120">
    </div>
    <hr style="border:0;border-top:1px solid var(--post-line);margin:18px 0">
    <div class="field">
      <label class="lbl">رمز فعلی (برای تغییر رمز)</label>
      <input class="form-control" type="password" name="current_password" autocomplete="current-password">
    </div>
    <div class="field">
      <label class="lbl">رمز جدید (اختیاری)</label>
      <input class="form-control" type="password" name="new_password" minlength="8" autocomplete="new-password">
      <div class="hint">حداقل ۸ کاراکتر. رمزها با PBKDF2 هش می‌شوند و قابل خواندن نیستند.</div>
    </div>
    <div class="field">
      <label class="lbl">تکرار رمز جدید</label>
      <input class="form-control" type="password" name="new_password2" minlength="8" autocomplete="new-password">
    </div>
    <button class="btn btn-primary w-100" type="submit">ذخیره تغییرات</button>
  </form>
  <hr style="border:0;border-top:1px solid var(--post-line);margin:18px 0">
  <h6 style="margin:0 0 8px">🔑 کلید API</h6>
  <p class="muted" style="font-size:.82rem;margin:0 0 10px">
    با این کلید می‌توانید از طریق API شخصی خودتان به داده‌های خود دسترسی داشته باشید.
    <br>هیچ‌کس (حتی مدیر) نمی‌تواند کلید شما را ببیند.
  </p>
  <form method="post" action="/account/api-key" onsubmit="return confirm('کلید فعلی باطل و کلید جدید ساخته شود؟')">
    <button class="btn btn-warning w-100">🔄 تولید کلید جدید</button>
  </form>
  {% if new_api_key %}
    <div class="alert alert-info mt-3" style="word-break:break-all">
      <b>کلید جدید شما (فقط یک بار نمایش داده می‌شود):</b>
      <code class="ltr" style="display:block;margin-top:6px;padding:8px;background:var(--post-bg-2);border-radius:6px">{{ new_api_key }}</code>
    </div>
  {% endif %}
</div></div>
{% endblock %}'''

# ── Admin panel ────────────────────────────────────────────────────────────

ADMIN_HOME = r'''{% extends "base" %}{% block content %}
<div class="flex flex-between items-center mb-3 flex-wrap gap-2">
  <h5 style="margin:0">⚙️ پنل مدیریت</h5>
  <div class="flex gap-2 flex-wrap">
    <a class="btn btn-sm btn-outline" href="/admin/users">👥 کاربران</a>
    <a class="btn btn-sm btn-outline" href="/admin/logs">📋 لاگ‌ها</a>
    <a class="btn btn-sm btn-outline" href="/admin/debug">🐛 دیباگ</a>
  </div>
</div>
<div class="grid" style="grid-template-columns:repeat(auto-fit,minmax(180px,1fr));margin-bottom:16px">
  <div class="card stat blue"><div class="stat-label">کاربران</div><div class="stat-value">{{ num_users }}</div><div class="stat-sub">{{ num_admins }} مدیر</div></div>
  <div class="card stat green"><div class="stat-label">مرسولات</div><div class="stat-value">{{ num_parcels }}</div></div>
  <div class="card stat blue"><div class="stat-label">رویدادها</div><div class="stat-value">{{ num_events }}</div></div>
  <div class="card stat red"><div class="stat-label">خطاها</div><div class="stat-value">{{ errors }}</div></div>
  <div class="card stat gray"><div class="stat-label">حجم دیتابیس</div><div class="stat-value">{{ db_size_str }}</div></div>
  <div class="card stat gray"><div class="stat-label">نسخه</div><div class="stat-value">{{ version }}</div><div class="stat-sub">uptime: {{ uptime }}</div></div>
</div>
<div class="card">
  <h6>📊 خلاصه فعالیت کاربران</h6>
  <div class="table-wrap">
    <table class="tb" dir="rtl">
      <thead><tr><th>کاربر</th><th>نقش</th><th>مرسولات</th><th>فعال</th><th>تحویل‌شده</th><th>آخرین ورود</th></tr></thead>
      <tbody>
      {% for u in users %}
        <tr>
          <td><b>{{ u.full_name }}</b> <span class="muted ltr">@{{ u.username }}</span></td>
          <td><span class="badge {{ 'badge-warning' if u.role=='owner' else 'badge-purple' if u.role=='admin' else 'badge-muted' }}">{{ u.role }}</span></td>
          <td>{{ u.parcel_count }}</td>
          <td>{{ u.active_count }}</td>
          <td>{{ u.delivered_count }}</td>
          <td class="ltr muted">{{ u.last_login or '—' }}</td>
        </tr>
      {% endfor %}
      </tbody>
    </table>
  </div>
</div>
{% endblock %}'''

ADMIN_USERS = r'''{% extends "base" %}{% block content %}
<div class="flex flex-between items-center mb-3 flex-wrap gap-2">
  <h5 style="margin:0">👥 کاربران</h5>
  <a class="btn btn-sm btn-outline" href="/admin">→ بازگشت</a>
</div>
<div class="card">
  <form method="get" class="flex gap-2 flex-wrap items-center mb-3">
    <input class="form-control" name="q" value="{{ current_q }}" placeholder="جستجو (نام، نام کاربری، ایمیل/تلفن)" style="flex:1;min-width:200px">
    <button class="btn btn-primary">🔍 جستجو</button>
  </form>
  <div class="table-wrap">
    <table class="tb" dir="rtl">
      <thead><tr><th>کاربر</th><th>نقش</th><th>وضعیت</th><th>تاریخ ثبت</th><th></th></tr></thead>
      <tbody>
      {% for u in users %}
        <tr>
          <td><b>{{ u.full_name }}</b> <span class="muted ltr">@{{ u.username }}</span>
            <div class="muted" style="font-size:.78rem">{{ u.contact }}</div></td>
          <td><span class="badge {{ 'badge-warning' if u.role=='owner' else 'badge-purple' if u.role=='admin' else 'badge-muted' }}">{{ u.role }}</span></td>
          <td>{% if u.active %}<span class="badge badge-success">فعال</span>{% else %}<span class="badge badge-muted">غیرفعال</span>{% endif %}</td>
          <td class="ltr muted">{{ u.created_at[:16] }}</td>
          <td><a class="btn btn-sm btn-outline" href="/admin/users/{{ u.id }}">مدیریت</a></td>
        </tr>
      {% else %}
        <tr><td colspan="5" class="muted" style="text-align:center;padding:32px">کاربری یافت نشد.</td></tr>
      {% endfor %}
      </tbody>
    </table>
  </div>
</div>
{% endblock %}'''

ADMIN_USER_DETAIL = r'''{% extends "base" %}{% block content %}
<div class="flex flex-between items-center mb-3 flex-wrap gap-2">
  <h5 style="margin:0">👤 مدیریت کاربر: {{ target.username }}</h5>
  <a class="btn btn-sm btn-outline" href="/admin/users">→ بازگشت</a>
</div>
{% if saved %}<div class="alert alert-success mb-3">ذخیره شد.</div>{% endif %}
<div class="row cols-8-4">
  <div class="card">
    <form method="post">
      <div class="field mb-3">
        <label class="lbl">نام و نام خانوادگی</label>
        <input class="form-control" name="full_name" value="{{ target.full_name }}" required maxlength="100">
      </div>
      <div class="field mb-3">
        <label class="lbl">ایمیل یا تلفن</label>
        <input class="form-control ltr" name="contact" value="{{ target.contact }}" required maxlength="120">
      </div>
      <div class="field mb-3">
        <label class="lbl">نقش</label>
        <select class="form-control" name="role" {% if user.role != 'owner' %}disabled{% endif %}>
          <option value="user" {% if target.role=='user' %}selected{% endif %}>user</option>
          <option value="admin" {% if target.role=='admin' %}selected{% endif %}>admin</option>
          <option value="owner" {% if target.role=='owner' %}selected{% endif %}>owner</option>
        </select>
        {% if user.role != 'owner' %}<div class="hint">فقط مالک می‌تواند نقش‌ها را تغییر دهد.</div>{% endif %}
      </div>
      <div class="field mb-3">
        <label class="lbl">وضعیت</label>
        <select class="form-control" name="active">
          <option value="1" {% if target.active %}selected{% endif %}>فعال</option>
          <option value="0" {% if not target.active %}selected{% endif %}>غیرفعال</option>
        </select>
      </div>
      <button class="btn btn-primary">ذخیره</button>
    </form>
  </div>
  <div>
    <div class="card">
      <h6>🔑 کلید API</h6>
      <p class="muted" style="font-size:.82rem">در صورت نیاز می‌توانید کلید کاربر را باطل و کلید جدید بسازید. خود کاربر هم می‌تواند این کار را از صفحه حسابش انجام دهد.</p>
      <form method="post" action="/admin/users/{{ target.id }}/api-key" onsubmit="return confirm('کلید فعلی باطل شود؟')">
        <button class="btn btn-warning w-100">🔄 تولید کلید جدید</button>
      </form>
      {% if new_api_key %}
        <div class="alert alert-info mt-3" style="word-break:break-all">
          <b>کلید جدید (فقط یک بار نمایش داده می‌شود):</b>
          <code class="ltr" style="display:block;margin-top:6px;padding:8px;background:var(--post-bg-2);border-radius:6px">{{ new_api_key }}</code>
        </div>
      {% endif %}
    </div>
    {% if user.role == 'owner' and target.id != user.id %}
    <div class="card mt-3">
      <h6>🗑 حذف کاربر</h6>
      <p class="muted" style="font-size:.82rem">حذف کاربر تمام مرسولات، رویدادها و لاگ‌های او را نیز حذف می‌کند.</p>
      <form method="post" action="/admin/users/{{ target.id }}/delete" onsubmit="return confirm('این کاربر و تمام داده‌هایش حذف شود؟')">
        <button class="btn btn-danger-ghost w-100">حذف کامل</button>
      </form>
    </div>
    {% endif %}
  </div>
</div>
{% endblock %}'''

ADMIN_LOGS = r'''{% extends "base" %}{% block content %}
<div class="flex flex-between items-center mb-3 flex-wrap gap-2">
  <h5 style="margin:0">📋 لاگ‌های سیستم</h5>
  <a class="btn btn-sm btn-outline" href="/admin">→ بازگشت</a>
</div>
<div class="card mb-3" style="padding:14px">
  <form method="get" class="flex gap-2 flex-wrap items-center">
    <input class="form-control" name="q" value="{{ current_q }}" placeholder="جستجو..." style="flex:1;min-width:180px">
    <select class="form-control" name="user_id" style="width:auto">
      <option value="">همه کاربران</option>
      {% for u in users %}
        <option value="{{ u.id }}" {% if user_filter == u.id|string %}selected{% endif %}>{{ u.full_name }} ({{ u.username }})</option>
      {% endfor %}
    </select>
    <select class="form-control" name="step" style="width:auto">
      <option value="">همه مراحل</option>
      {% for step, cnt in step_counts %}
        <option value="{{ step }}" {% if current_step == step %}selected{% endif %}>{{ step }} ({{ cnt }})</option>
      {% endfor %}
    </select>
    <select class="form-control" name="limit" style="width:auto">
      {% for opt in [100, 500, 1000, 2000] %}
        <option value="{{ opt }}" {% if opt == limit %}selected{% endif %}>حداکثر {{ opt }}</option>
      {% endfor %}
    </select>
    <button class="btn btn-primary">🔍 فیلتر</button>
  </form>
</div>
<div class="card" style="padding:0;overflow:hidden">
  <div class="table-wrap">
    <table class="tb" dir="ltr">
      <thead><tr><th>Time</th><th>User</th><th>Parcel</th><th>Step</th><th>Message</th></tr></thead>
      <tbody>
      {% for l in logs %}
        <tr>
          <td class="ltr muted" style="font-size:.78rem">{{ l.timestamp[:19] }}</td>
          <td>{% if l.username %}<span class="badge badge-info">{{ l.username }}</span>{% else %}<span class="muted">—</span>{% endif %}</td>
          <td>{% if l.parcel_id %}<span class="ltr muted">#{{ l.parcel_id }}</span>{% else %}<span class="muted">—</span>{% endif %}</td>
          <td><span class="badge {{ step_classes.get(l.step, 'badge-muted') }}">{{ l.step }}</span></td>
          <td dir="rtl" style="font-size:.83rem">{{ l.message|render_log_msg }}</td>
        </tr>
      {% else %}
        <tr><td colspan="5" class="muted" style="text-align:center;padding:32px">هیچ لاگی یافت نشد.</td></tr>
      {% endfor %}
      </tbody>
    </table>
  </div>
</div>
{% endblock %}'''

ADMIN_DEBUG = r'''{% extends "base" %}{% block content %}
<div class="flex flex-between items-center mb-3 flex-wrap gap-2">
  <h5 style="margin:0">🐛 دامپ‌های دیباگ</h5>
  <a class="btn btn-sm btn-outline" href="/admin">→ بازگشت</a>
</div>
<div class="card">
  <p class="muted" style="font-size:.85rem">
    فایل‌های HTML ذخیره‌شده از اسکرپ‌های ناموفق. حداکثر {{ keep_files }} فایل نگه داشته می‌شود.
    <br>این فایل‌ها ممکن است حاوی اطلاعات مرسولات باشند — دسترسی فقط برای مدیران است.
  </p>
  {% if files %}
    <div class="table-wrap">
      <table class="tb">
        <thead><tr><th>Filename</th><th>Size</th><th>Modified</th><th></th></tr></thead>
        <tbody>
        {% for f in files %}
          <tr>
            <td class="ltr" style="font-family:var(--post-mono);font-size:.8rem">{{ f.name }}</td>
            <td>{{ f.size_str }}</td>
            <td class="ltr muted">{{ f.mtime }}</td>
            <td><a class="btn btn-sm btn-outline" href="/debug/{{ f.name }}" target="_blank">نمایش</a></td>
          </tr>
        {% endfor %}
        </tbody>
      </table>
    </div>
  {% else %}
    <p class="muted">هیچ فایلی موجود نیست.</p>
  {% endif %}
</div>
{% endblock %}'''

NOTFOUND = r'''{% extends "base" %}{% block content %}
<div class="card empty" style="max-width:520px;margin:40px auto">
  <div class="icon">🔍</div><h5>صفحه پیدا نشد</h5>
  <p class="muted">این صفحه وجود ندارد یا دیگر در دسترس نیست.</p>
  <div class="flex gap-2 flex-wrap" style="justify-content:center">
    <a class="btn btn-primary" href="/">🏠 بازگشت به صفحه اصلی</a>
  </div>
</div>{% endblock %}'''

TEMPLATES = {
    "base": BASE, "login": LOGIN, "register": REGISTER,
    "index": INDEX, "detail": DETAIL, "account": ACCOUNT,
    "admin_home": ADMIN_HOME, "admin_users": ADMIN_USERS,
    "admin_user_detail": ADMIN_USER_DETAIL,
    "admin_logs": ADMIN_LOGS, "admin_debug": ADMIN_DEBUG,
    "notfound": NOTFOUND,
}
app.jinja_env.loader = DictLoader(TEMPLATES)


@app.template_filter("render_log_msg")
def render_log_msg(msg):
    esc = str(escape(msg or ""))
    esc = re.sub(
        r"\[debug/([A-Za-z0-9_.\-]+\.html)\]",
        r'<a href="/debug/\1" target="_blank" class="debug-link">[debug/\1]</a>',
        esc,
    )
    return Markup(esc)


# ═══════════════════════════════════════════════════════════════════════════
# ERROR HANDLERS
# ═══════════════════════════════════════════════════════════════════════════

@app.errorhandler(401)
def unauthorized(e):
    if request.path.startswith("/api/"):
        return jsonify(ok=False, error="احراز هویت لازم است."), 401
    return redirect(url_for("login"))


@app.errorhandler(403)
def forbidden(e):
    if request.path.startswith("/api/"):
        return jsonify(ok=False, error="دسترسی مجاز نیست."), 403
    return render_template("notfound", title="دسترسی مجاز نیست"), 403


@app.errorhandler(404)
def not_found(e):
    if request.path.startswith("/api/"):
        return jsonify(ok=False, error="پیدا نشد."), 404
    return render_template("notfound", title="صفحه پیدا نشد"), 404


# ═══════════════════════════════════════════════════════════════════════════
# AUTH ROUTES
# ═══════════════════════════════════════════════════════════════════════════

@app.get("/api/username-available")
def api_username_available():
    """Real-time username availability check."""
    u = (request.args.get("u") or "").strip().lower()
    if len(u) < 3 or not re.fullmatch(r"[a-z0-9_]+", u):
        return jsonify(available=False, error="invalid")
    with db() as c:
        row = c.execute("SELECT 1 FROM users WHERE username=?", (u,)).fetchone()
    return jsonify(available=row is None)


@app.route("/register", methods=["GET", "POST"])
def register():
    """Register a new user. First user becomes owner."""
    error = None
    if request.method == "POST":
        username = (request.form.get("username") or "").strip().lower()
        full_name = (request.form.get("full_name") or "").strip()
        contact = (request.form.get("contact") or "").strip()
        pw = request.form.get("password") or ""
        pw2 = request.form.get("password2") or ""

        if not re.fullmatch(r"[a-z0-9_]{3,32}", username):
            error = "نام کاربری باید ۳ تا ۳۲ کاراکتر انگلیسی/عدد باشد."
        elif not full_name or len(full_name) > 100:
            error = "نام و نام خانوادگی الزامی است."
        elif not contact or len(contact) > 120:
            error = "ایمیل یا شماره تلفن الزامی است."
        elif len(pw) < 8:
            error = "رمز عبور باید حداقل ۸ کاراکتر باشد."
        elif pw != pw2:
            error = "رمزها یکسان نیستند."
        else:
            with db() as c:
                # First user ever → owner
                total = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
                role = "owner" if total == 0 else "user"
                try:
                    cur = c.execute(
                        "INSERT INTO users(username,full_name,contact,password_hash,role,active,created_at) "
                        "VALUES(?,?,?,?,?,1,?)",
                        (username, full_name, contact, hash_password(pw), role, now_iso()),
                    )
                    uid = cur.lastrowid
                except Exception as e:
                    if "UNIQUE" in str(e):
                        error = "این نام کاربری قبلاً گرفته شده است."
                    else:
                        error = "خطا در ثبت‌نام."
                    uid = None
            if uid:
                session["uid"] = uid
                session.permanent = True
                return redirect(url_for("index"))
    return render_template("register", error=error)


@app.route("/login", methods=["GET", "POST"])
def login():
    """Authenticate a user and start a session."""
    error = None
    if request.method == "POST":
        username = (request.form.get("username") or "").strip().lower()
        pw = request.form.get("password") or ""
        with db() as c:
            row = c.execute(
                "SELECT id,password_hash,active FROM users WHERE username=?", (username,)
            ).fetchone()
        if row and row["active"] and verify_password(pw, row["password_hash"]):
            session["uid"] = row["id"]
            session.permanent = True
            with db() as c:
                c.execute("UPDATE users SET last_login=? WHERE id=?", (now_iso(), row["id"]))
            return redirect(request.args.get("next") or url_for("index"))
        error = "نام کاربری یا رمز عبور اشتباه است."
    return render_template("login", error=error)


@app.post("/logout")
def logout():
    """Clear the session."""
    session.clear()
    return redirect(url_for("login"))


# ═══════════════════════════════════════════════════════════════════════════
# ACCOUNT ROUTES (self)
# ═══════════════════════════════════════════════════════════════════════════

@app.route("/account", methods=["GET", "POST"])
@login_required
def account():
    """Edit own profile and password."""
    user = current_user()
    saved = error = None
    if request.method == "POST":
        full_name = (request.form.get("full_name") or "").strip()
        contact = (request.form.get("contact") or "").strip()
        cur_pw = request.form.get("current_password") or ""
        new_pw = request.form.get("new_password") or ""
        new_pw2 = request.form.get("new_password2") or ""
        if not full_name:
            error = "نام الزامی است."
        elif new_pw:
            if len(new_pw) < 8:
                error = "رمز جدید باید حداقل ۸ کاراکتر باشد."
            elif new_pw != new_pw2:
                error = "رمزهای جدید یکسان نیستند."
            else:
                with db() as c:
                    row = c.execute("SELECT password_hash FROM users WHERE id=?", (user["id"],)).fetchone()
                if not verify_password(cur_pw, row["password_hash"]):
                    error = "رمز فعلی اشتباه است."
        if not error:
            with db() as c:
                if new_pw:
                    c.execute("UPDATE users SET full_name=?,contact=?,password_hash=? WHERE id=?",
                              (full_name, contact, hash_password(new_pw), user["id"]))
                else:
                    c.execute("UPDATE users SET full_name=?,contact=? WHERE id=?",
                              (full_name, contact, user["id"]))
            saved = True
            g._user = None  # refresh cache
    return render_template("account", user=current_user(), saved=saved, error=error, new_api_key=None)


@app.post("/account/api-key")
@login_required
def account_rotate_api_key():
    """Rotate the caller's API key and show it once."""
    user = current_user()
    key = new_api_key()
    with db() as c:
        c.execute("UPDATE users SET api_key_hash=?, api_key_created_at=? WHERE id=?",
                  (_sha256(key), now_iso(), user["id"]))
    return render_template("account", user=current_user(), saved=None, error=None, new_api_key=key)


# ═══════════════════════════════════════════════════════════════════════════
# DASHBOARD
# ═══════════════════════════════════════════════════════════════════════════

@app.get("/")
@login_required
def index():
    """Dashboard: caller's own parcels."""
    user = current_user()
    with db() as c:
        rows = c.execute("""
            SELECT p.*,
                (SELECT date_str FROM events e WHERE e.parcel_id=p.id
                 ORDER BY CAST(e.seq AS INTEGER) DESC, e.id DESC LIMIT 1) last_date,
                (SELECT description FROM events e WHERE e.parcel_id=p.id
                 ORDER BY CAST(e.seq AS INTEGER) DESC, e.id DESC LIMIT 1) last_desc
            FROM parcels p WHERE p.user_id=? ORDER BY p.id DESC""",
            (user["id"],)).fetchall()
    now = datetime.now(IRAN_TZ)
    parcels = []
    for r in rows:
        d = dict(r)
        d["delivered_expired"] = is_delivery_expired(r, now)
        parcels.append(d)
    return render_template("index", parcels=parcels, user=user)


@app.get("/parcel/<int:pid>")
@login_required
def parcel_detail(pid):
    """Detail page for one parcel. Owner/admin can view any parcel."""
    user = current_user()
    with db() as c:
        parcel = c.execute("SELECT * FROM parcels WHERE id=?", (pid,)).fetchone()
        if not parcel or not owns_parcel(parcel, user) or is_delivered_row(parcel):
            abort(404)
        events = c.execute(
            "SELECT * FROM events WHERE parcel_id=? ORDER BY CAST(seq AS INTEGER) DESC, id DESC",
            (pid,)).fetchall()
        runs = c.execute(
            "SELECT * FROM runs WHERE parcel_id=? ORDER BY id DESC LIMIT 30", (pid,)).fetchall()
        logs = c.execute(
            "SELECT * FROM logs WHERE parcel_id=? ORDER BY id DESC LIMIT 50", (pid,)).fetchall()
    return render_template("detail", p=parcel, events=events, days=group_by_day(events),
                           runs=runs, last_logs=list(reversed(logs)), user=user)


@app.post("/parcel/<int:pid>/delete")
@login_required
def delete_from_page(pid):
    user = current_user()
    with db() as c:
        parcel = c.execute("SELECT * FROM parcels WHERE id=?", (pid,)).fetchone()
        if not parcel or not owns_parcel(parcel, user):
            abort(404)
    with STATE_LOCK:
        if pid in ACTIVE:
            abort(409, "ابتدا صبر کنید تا رهگیری تمام شود.")
    with db() as c:
        delete_parcel_cascade(c, pid)
    return redirect(url_for("index"))


# ═══════════════════════════════════════════════════════════════════════════
# ADMIN / OWNER ROUTES
# ═══════════════════════════════════════════════════════════════════════════

STEP_BADGE_CLASSES = {
    "start": "badge-info", "loading": "badge-info", "captcha": "badge-cyan",
    "waiting_captcha": "badge-warning", "submit": "badge-info",
    "loaded": "badge-success", "delivered": "badge-delivered",
    "out_for_delivery": "badge-purple", "expired": "badge-muted",
    "end": "badge-info", "error": "badge-danger", "timeout": "badge-danger",
    "captcha_wrong": "badge-danger",
}


def _fmt_bytes(n: int) -> str:
    f = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if f < 1024:
            return f"{int(f)} {unit}" if unit == "B" else f"{f:.1f} {unit}"
        f /= 1024
    return f"{f:.1f} TB"


def _fmt_duration(secs: float) -> str:
    secs = int(max(0, secs))
    d, r = divmod(secs, 86400); h, r = divmod(r, 3600); m, s = divmod(r, 60)
    if d: return f"{d}d {h}h {m}m"
    if h: return f"{h}h {m}m"
    if m: return f"{m}m {s}s"
    return f"{s}s"


@app.get("/admin")
@admin_required
def admin_home():
    """Admin dashboard: system stats and per-user summary."""
    user = current_user()
    with db() as c:
        users = c.execute("""
            SELECT u.id,u.username,u.full_name,u.role,u.active,u.last_login,
              (SELECT COUNT(*) FROM parcels WHERE user_id=u.id) parcel_count,
              (SELECT COUNT(*) FROM parcels WHERE user_id=u.id AND COALESCE(paused,0)=0) active_count,
              (SELECT COUNT(*) FROM parcels WHERE user_id=u.id AND delivered=1) delivered_count
            FROM users u ORDER BY (u.role='owner') DESC, (u.role='admin') DESC, u.id ASC
        """).fetchall()
        num_users = len(users)
        num_admins = sum(1 for u in users if u["role"] in ("admin", "owner"))
        num_parcels = c.execute("SELECT COUNT(*) FROM parcels").fetchone()[0]
        num_events = c.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        errors = c.execute(
            "SELECT COUNT(*) FROM logs WHERE step IN ('error','captcha_wrong','timeout','expired')"
        ).fetchone()[0]
    try:
        db_size = DB_PATH.stat().st_size if DB_PATH.exists() else 0
    except OSError:
        db_size = 0
    now = datetime.now(IRAN_TZ)
    return render_template("admin_home", user=user, users=[dict(u) for u in users],
                           num_users=num_users, num_admins=num_admins,
                           num_parcels=num_parcels, num_events=num_events, errors=errors,
                           db_size_str=_fmt_bytes(db_size), version=APP_VERSION,
                           uptime=_fmt_duration((now - APP_START_TIME).total_seconds()))


@app.get("/admin/users")
@admin_required
def admin_users():
    """List all users, with optional search."""
    user = current_user()
    q = (request.args.get("q") or "").strip()[:100]
    with db() as c:
        if q:
            rows = c.execute(
                "SELECT * FROM users WHERE username LIKE ? OR full_name LIKE ? OR contact LIKE ? "
                "ORDER BY (role='owner') DESC, (role='admin') DESC, id ASC",
                (f"%{q}%", f"%{q}%", f"%{q}%")).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM users ORDER BY (role='owner') DESC, (role='admin') DESC, id ASC"
            ).fetchall()
    return render_template("admin_users", user=user, users=[dict(r) for r in rows], current_q=q)


@app.route("/admin/users/<int:uid>", methods=["GET", "POST"])
@admin_required
def admin_user_detail(uid):
    """View / edit a user. Only owner can change role or delete."""
    user = current_user()
    saved = False
    if request.method == "POST":
        full_name = (request.form.get("full_name") or "").strip()
        contact = (request.form.get("contact") or "").strip()
        active = 1 if request.form.get("active") == "1" else 0
        new_role = request.form.get("role") or None
        with db() as c:
            if user["role"] == "owner" and new_role in ("user", "admin", "owner"):
                c.execute("UPDATE users SET full_name=?,contact=?,active=?,role=? WHERE id=?",
                          (full_name, contact, active, new_role, uid))
            else:
                c.execute("UPDATE users SET full_name=?,contact=?,active=? WHERE id=?",
                          (full_name, contact, active, uid))
        saved = True
    with db() as c:
        row = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if not row:
        abort(404)
    return render_template("admin_user_detail", user=user, target=dict(row), saved=saved, new_api_key=None)


@app.post("/admin/users/<int:uid>/api-key")
@admin_required
def admin_user_rotate_key(uid):
    """Rotate another user's API key and show it once."""
    user = current_user()
    key = new_api_key()
    with db() as c:
        c.execute("UPDATE users SET api_key_hash=?, api_key_created_at=? WHERE id=?",
                  (_sha256(key), now_iso(), uid))
        row = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if not row:
        abort(404)
    return render_template("admin_user_detail", user=user, target=dict(row), saved=None, new_api_key=key)


@app.post("/admin/users/<int:uid>/delete")
@admin_required
def admin_user_delete(uid):
    """Owner-only: delete a user and everything they own."""
    user = current_user()
    if user["role"] != "owner" or uid == user["id"]:
        abort(403)
    with db() as c:
        c.execute("DELETE FROM users WHERE id=?", (uid,))
    return redirect(url_for("admin_users"))


@app.get("/admin/logs")
@admin_required
def admin_logs():
    """Global log viewer, filterable by user, step, and text."""
    user = current_user()
    step_filter = (request.args.get("step") or "").strip()[:50]
    q_filter = (request.args.get("q") or "").strip()[:100]
    user_filter = (request.args.get("user_id") or "").strip()
    try:
        limit = int(request.args.get("limit", 500))
    except (TypeError, ValueError):
        limit = 500
    limit = max(20, min(limit, 2000))

    where, params = [], []
    if step_filter:
        where.append("l.step = ?"); params.append(step_filter)
    if user_filter.isdigit():
        where.append("l.user_id = ?"); params.append(int(user_filter))
    if q_filter:
        where.append("(l.message LIKE ? OR p.tracking_number LIKE ?)")
        params.extend([f"%{q_filter}%", f"%{q_filter}%"])
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""

    with db() as c:
        rows = c.execute(
            "SELECT l.*, u.username, p.tracking_number "
            "FROM logs l "
            "LEFT JOIN users u ON u.id = l.user_id "
            "LEFT JOIN parcels p ON p.id = l.parcel_id "
            + where_sql + " ORDER BY l.id DESC LIMIT ?",
            params + [limit]).fetchall()
        step_counts = [(r["step"], r["n"]) for r in c.execute(
            "SELECT step, COUNT(*) AS n FROM logs GROUP BY step ORDER BY n DESC").fetchall()]
        users = [dict(r) for r in c.execute(
            "SELECT id,username,full_name FROM users ORDER BY full_name").fetchall()]

    return render_template("admin_logs", user=user, logs=[dict(r) for r in rows],
                           step_counts=step_counts, step_classes=STEP_BADGE_CLASSES,
                           users=users, user_filter=user_filter,
                           current_step=step_filter, current_q=q_filter, limit=limit)


@app.get("/admin/debug")
@admin_required
def admin_debug():
    """List debug HTML dumps (owner/admin only)."""
    user = current_user()
    files = []
    for f in sorted(DEBUG_DIR.glob("*.html"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            files.append({
                "name": f.name,
                "size_str": _fmt_bytes(f.stat().st_size),
                "mtime": datetime.fromtimestamp(f.stat().st_mtime, IRAN_TZ).strftime("%Y-%m-%d %H:%M"),
            })
        except OSError:
            pass
    return render_template("admin_debug", user=user, files=files, keep_files=DEBUG_KEEP_FILES)


# ═══════════════════════════════════════════════════════════════════════════
# FILE SERVING
# ═══════════════════════════════════════════════════════════════════════════

@app.get("/captchas/<path:name>")
@login_required
def captcha_file(name):
    """Serve temporary CAPTCHA PNGs (login required)."""
    return send_from_directory(str(CAPTCHA_DIR), name, max_age=0)


@app.get("/couriers/<path:name>")
@login_required
def courier_file(name):
    """Serve downloaded courier photos (login required)."""
    return send_from_directory(str(COURIER_DIR), name, max_age=86400)


@app.get("/debug/<name>")
@admin_required
def debug_file(name):
    """Serve HTML debug dumps — owner/admin only. Rejects path traversal."""
    if not name.endswith(".html") or "/" in name or "\\" in name or ".." in name:
        abort(404)
    return send_from_directory(str(DEBUG_DIR), name, max_age=0)


# ═══════════════════════════════════════════════════════════════════════════
# API (Bearer token or session)
# ═══════════════════════════════════════════════════════════════════════════

@app.get("/api/parcels")
@api_auth_required
def api_list():
    """List the caller's parcels."""
    user = g.api_user
    with db() as c:
        rows = c.execute("SELECT * FROM parcels WHERE user_id=? ORDER BY id DESC",
                         (user["id"],)).fetchall()
    return jsonify([dict(x) for x in rows])


@app.post("/api/parcels")
@api_auth_required
def api_add():
    """Create a parcel owned by the caller and start tracking."""
    user = g.api_user
    data = request.get_json(silent=True) or request.form.to_dict()
    number = str(data.get("tracking_number", "")).strip()
    label = str(data.get("label", "")).strip()[:200]
    if not re.fullmatch(r"\d{13,24}", number):
        return jsonify(ok=False, error="شماره مرسوله باید ۱۳ تا ۲۴ رقم باشد."), 400
    try:
        with db() as c:
            cur = c.execute(
                "INSERT INTO parcels(user_id,tracking_number,label,created_at) VALUES(?,?,?,?)",
                (user["id"], number, label or None, now_iso()))
            pid = cur.lastrowid
    except Exception as e:
        if "UNIQUE" in str(e):
            return jsonify(ok=False, error="این مرسوله قبلاً ثبت شده است."), 409
        raise
    start_tracking(pid, number, user["id"])
    return jsonify(ok=True, parcel_id=pid, tracking_number=number)


@app.get("/api/parcels/<int:pid>")
@api_auth_required
def api_get(pid):
    user = g.api_user
    with db() as c:
        p = c.execute("SELECT * FROM parcels WHERE id=?", (pid,)).fetchone()
        if not p or not owns_parcel(p, user):
            return jsonify(ok=False, error="مرسوله پیدا نشد."), 404
        events = c.execute(
            "SELECT * FROM events WHERE parcel_id=? ORDER BY CAST(seq AS INTEGER) DESC, id DESC",
            (pid,)).fetchall()
        runs = c.execute(
            "SELECT * FROM runs WHERE parcel_id=? ORDER BY id DESC LIMIT 30", (pid,)).fetchall()
    return jsonify(parcel=dict(p), events=[dict(x) for x in events], runs=[dict(x) for x in runs])


@app.get("/api/parcels/<int:pid>/delivery")
@api_auth_required
def api_delivery(pid):
    user = g.api_user
    with db() as c:
        p = c.execute("SELECT * FROM parcels WHERE id=?", (pid,)).fetchone()
        if not p or not owns_parcel(p, user):
            return jsonify(ok=False, error="مرسوله پیدا نشد."), 404
        if not is_delivered_row(p):
            return jsonify(ok=False, error="این مرسوله هنوز تحویل داده نشده است."), 409
        events = c.execute(
            "SELECT * FROM events WHERE parcel_id=? ORDER BY CAST(seq AS INTEGER) DESC, id DESC",
            (pid,)).fetchall()
    return jsonify(ok=True, tracking_number=p["tracking_number"], label=p["label"],
                   courier_name=p["courier_name"], courier_img=p["courier_img"],
                   delivered_at=p["delivered_at"], days=group_by_day(events))


@app.delete("/api/parcels/<int:pid>")
@api_auth_required
def api_delete(pid):
    user = g.api_user
    with db() as c:
        p = c.execute("SELECT * FROM parcels WHERE id=?", (pid,)).fetchone()
        if not p or not owns_parcel(p, user):
            return jsonify(ok=False, error="مرسوله پیدا نشد."), 404
    with STATE_LOCK:
        if pid in ACTIVE:
            return jsonify(ok=False, error="این مرسوله در حال رهگیری است."), 409
    with db() as c:
        delete_parcel_cascade(c, pid)
    with STATE_LOCK:
        RUNS.pop(pid, None)
    return jsonify(ok=True)


@app.post("/api/parcels/<int:pid>/track")
@api_auth_required
def api_track(pid):
    user = g.api_user
    with db() as c:
        p = c.execute("SELECT * FROM parcels WHERE id=?", (pid,)).fetchone()
        if not p or not owns_parcel(p, user):
            return jsonify(ok=False, error="مرسوله پیدا نشد."), 404
        if p["delivered"] or (p["paused_reason"] or "") == DELIVERED_REASON:
            return jsonify(ok=False, error="این مرسوله قبلاً تحویل گیرنده شده است."), 409
        if (p["paused_reason"] or "") == EXPIRED_REASON:
            return jsonify(ok=False, error="اطلاعات این مرسوله منقضی شده است."), 409
        c.execute("UPDATE parcels SET paused=0,paused_reason=NULL WHERE id=?", (pid,))
    with STATE_LOCK:
        if pid in ACTIVE:
            return jsonify(ok=False, error="این مرسوله در حال حاضر در حال رهگیری است."), 409
    start_tracking(pid, p["tracking_number"], p["user_id"])
    return jsonify(ok=True, message="رهگیری آغاز شد.")


@app.post("/api/parcels/<int:pid>/captcha")
@api_auth_required
def api_captcha(pid):
    user = g.api_user
    with db() as c:
        p = c.execute("SELECT * FROM parcels WHERE id=?", (pid,)).fetchone()
        if not p or not owns_parcel(p, user):
            return jsonify(ok=False, error="مرسوله پیدا نشد."), 404
    data = request.get_json(silent=True) or {}
    code = str(data.get("code", "")).strip()
    if not re.fullmatch(r"\d{4}", code):
        return jsonify(ok=False, error="کد امنیتی باید دقیقاً چهار رقم باشد."), 400
    with STATE_LOCK:
        event = CAPTCHA_EVENTS.get(pid)
        if pid not in ACTIVE or event is None or event.is_set():
            return jsonify(ok=False, error="در حال حاضر کپچایی برای این مرسوله منتظر پاسخ نیست."), 409
        CAPTCHA_CODES[pid] = code
        event.set()
    return jsonify(ok=True, message="کد دریافت شد.")


@app.get("/api/status/<int:pid>")
@api_auth_required
def api_status(pid):
    user = g.api_user
    with db() as c:
        p = c.execute("SELECT * FROM parcels WHERE id=?", (pid,)).fetchone()
        if not p or not owns_parcel(p, user):
            return jsonify(ok=False, error="مرسوله پیدا نشد."), 404
    return jsonify(get_state(pid))


@app.get("/api/active_status")
@api_auth_required
def api_active_status():
    """Live status of all runs the caller can see."""
    user = g.api_user
    with STATE_LOCK:
        snapshot = {pid: st for pid, st in RUNS.items()}
    result = {}
    for pid, st in snapshot.items():
        # Filter by ownership
        with db() as c:
            p = c.execute("SELECT user_id FROM parcels WHERE id=?", (pid,)).fetchone()
        if not p or (user["role"] not in ("owner", "admin") and p["user_id"] != user["id"]):
            continue
        steps = st.steps
        latest = steps[-1] if steps else {"step": "", "msg": "", "data": {}}
        captcha_expires = (latest.get("data") or {}).get("expires") if latest.get("step") == "waiting_captcha" else None
        terminal = _terminal_reason(steps) if st.done else None
        result[str(pid)] = {
            "running": st.running, "done": st.done, "terminal": terminal,
            "latest_step": latest.get("step", ""), "latest_msg": latest.get("msg", ""),
            "captcha_orig": (latest.get("data") or {}).get("orig") if latest.get("step") == "waiting_captcha" else None,
            "captcha_expires": captcha_expires,
        }
    return jsonify(result)


# ═══════════════════════════════════════════════════════════════════════════
# HELPERS (shared with v1)
# ═══════════════════════════════════════════════════════════════════════════

def delete_parcel_cascade(c, pid: int) -> bool:
    if not c.execute("SELECT 1 FROM parcels WHERE id=?", (pid,)).fetchone():
        return False
    c.execute("DELETE FROM events WHERE parcel_id=?", (pid,))
    c.execute("DELETE FROM runs   WHERE parcel_id=?", (pid,))
    c.execute("DELETE FROM logs   WHERE parcel_id=?", (pid,))
    c.execute("DELETE FROM parcels WHERE id=?", (pid,))
    return True


def is_expired(row) -> bool:
    try:
        return (row["paused_reason"] or "") == EXPIRED_REASON
    except (KeyError, IndexError, TypeError):
        return False


def is_delivered_row(row) -> bool:
    try:
        return bool(row["delivered"]) or (row["paused_reason"] or "") == DELIVERED_REASON
    except (KeyError, IndexError, TypeError):
        return False


def _add_months(dt: datetime, months: int) -> datetime:
    month = dt.month - 1 + months
    year = dt.year + month // 12
    month = month % 12 + 1
    leap = year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
    dim = [31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1]
    return dt.replace(year=year, month=month, day=min(dt.day, dim))


def is_delivery_expired(row, now: datetime | None = None) -> bool:
    try:
        delivered = bool(row["delivered"]) or (row["paused_reason"] or "") == DELIVERED_REASON
        if not delivered:
            return False
        ts = row["delivered_at"]
        if not ts:
            return False
        t = datetime.fromisoformat(ts)
        if t.tzinfo is None:
            t = t.replace(tzinfo=IRAN_TZ)
        return (now or datetime.now(IRAN_TZ)) >= _add_months(t, 6)
    except Exception:
        return False


def group_by_day(events) -> list[dict]:
    days = []
    for e in events:
        d = dict(e)
        key = d.get("date_str") or "—"
        if not days or days[-1]["date"] != key:
            days.append({"date": key, "events": []})
        days[-1]["events"].append(d)
    return days


def _age_str(iso_ts: str | None, now: datetime) -> str:
    if not iso_ts:
        return "—"
    try:
        t = datetime.fromisoformat(iso_ts)
        if t.tzinfo is None:
            t = t.replace(tzinfo=IRAN_TZ)
        delta = (now - t).total_seconds()
    except Exception:
        return "—"
    if delta < 0: return "just now"
    if delta < 60: return f"{int(delta)}s ago"
    if delta < 3600: return f"{int(delta/60)}m ago"
    if delta < 86400: return f"{int(delta/3600)}h ago"
    return f"{int(delta/86400)}d ago"


# ═══════════════════════════════════════════════════════════════════════════
# STARTUP
# ═══════════════════════════════════════════════════════════════════════════

def bootstrap():
    """Initialize the database, prune old files, and start the scheduler."""
    init_db()
    # Clean up unsolved CAPTCHAs from previous runs.
    for f in CAPTCHA_DIR.glob("captcha_*.png"):
        f.unlink(missing_ok=True)
    prune_solved_captchas()

    if not scheduler.running:
        scheduler.add_job(
            hourly_job, CronTrigger(minute=0, timezone=IRAN_TZ),
            id="hourly_tracking", max_instances=1, coalesce=True,
            misfire_grace_time=300, replace_existing=True)
        scheduler.start()
        atexit.register(lambda: scheduler.shutdown(wait=False) if scheduler.running else None)

    print("=" * 62)
    print(f"  Iran-Manual-Post-Tracker v{APP_VERSION} : http://{HOST}:{PORT}")
    print(f"  Database           : {DB_PATH}")
    print(f"  Debug HTML dumps   : {DEBUG_DIR} (keep last {DEBUG_KEEP_FILES})")
    print(f"  Captchas (temp)    : {CAPTCHA_DIR}")
    print(f"  Captchas (solved)  : {SOLVED_DIR} (retain {SOLVED_RETENTION_DAYS} days)")
    print(f"  CAPTCHA timeout    : {CAPTCHA_TIMEOUT}s")
    print(f"  Auth               : session + per-user Bearer API key")
    print(f"  Roles              : owner / admin / user")
    print(f"  Mode               : manual CAPTCHA (OCR disabled)")
    print(f"  Process model      : single process (no multi-worker)")
    print("=" * 62)


if __name__ == "__main__":
    bootstrap()
    app.run(host=HOST, port=PORT, debug=False, threaded=True, use_reloader=False)
# 😉
