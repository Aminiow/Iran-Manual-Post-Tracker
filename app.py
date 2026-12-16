#!/usr/bin/env python3
"""
Manual-Iran-Post-Tracker — Self-hosted Iran Post parcel tracking dashboard.

A single-file Flask application that scrapes https://tracking.post.ir,
handles the site's manual CAPTCHA entry, and stores everything locally in
SQLite. Designed to run comfortably on Termux / Android, a Raspberry Pi, or
any small Linux box.

Features
--------
- Hourly tracking of all active parcels (APScheduler + cron trigger)
- Manual CAPTCHA entry per parcel — no OCR, no automated solving
- Automatic pause on: delivered, expired (>6 months), wrong CAPTCHA, timeout
- Delivered parcels show courier photo + name from the tracking page
- "Out for delivery" state shows a courier card on the dashboard (non-pausing)
- Delivered parcels older than 6 months show an extra "expired" tag
- Delivery popup with full day-grouped history
- Rich logs page with filters, stats, and developer info
- Post.ir visual style, full dark mode, mobile-friendly, RTL

Process model
-------------
Run as a single process with the reloader disabled:

    python app.py

`BackgroundScheduler` is started only from `bootstrap()`, and the in-memory
run state (`STATE_LOCK`, `RUNS`, `ACTIVE`, `CAPTCHA_EVENTS`, `CAPTCHA_CODES`)
lives in process memory — do not run across multiple worker processes.

LAN access
----------
    HOST=0.0.0.0 python app.py

Security note: `HOST=0.0.0.0` exposes the app to your local network with no
authentication. Only use it on trusted networks.

License: MIT. Personal use only. Not affiliated with or endorsed by Iran Post.
"""

from __future__ import annotations

import atexit
import hashlib
import json
import os
import re
import sys
import threading
import time
import traceback
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from bs4 import BeautifulSoup
from flask import (Flask, abort, jsonify, redirect, render_template,
                   request, send_from_directory, url_for)
from jinja2 import DictLoader
from markupsafe import Markup, escape

# ═══════════════════════════════════════════════════════════════════════════
# CONFIG
# ═══════════════════════════════════════════════════════════════════════════

# Upstream endpoints.
BASE_URL = "https://tracking.post.ir"
TRACK_URL = f"{BASE_URL}/search.aspx?id={{}}"
CAPTCHA_URL = f"{BASE_URL}/search.aspx?captcha=1&t={{}}"

# Filesystem layout. All paths are overridable via environment variables.
HERE = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("DB_PATH", HERE / "tracker.db"))
CAPTCHA_DIR = Path(os.environ.get("CAPTCHA_DIR", HERE / "captchas"))
SOLVED_DIR = Path(os.environ.get("SOLVED_DIR", CAPTCHA_DIR / "solved"))
COURIER_DIR = Path(os.environ.get("COURIER_DIR", HERE / "couriers"))
DEBUG_DIR = Path(os.environ.get("DEBUG_DIR", HERE / "debug"))

# Create the directories eagerly — the app assumes they exist.
CAPTCHA_DIR.mkdir(parents=True, exist_ok=True)
SOLVED_DIR.mkdir(parents=True, exist_ok=True)
COURIER_DIR.mkdir(parents=True, exist_ok=True)
DEBUG_DIR.mkdir(parents=True, exist_ok=True)

# Server binding and timeouts.
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "5000"))
CAPTCHA_TIMEOUT = int(os.environ.get("CAPTCHA_TIMEOUT", "300"))  # seconds
REQUEST_TIMEOUT = (12, 25)  # (connect, read) seconds

# Iran Standard Time (UTC+03:30). Used everywhere the app reasons about "now".
IRAN_TZ = timezone(timedelta(hours=3, minutes=30), "IRST")

# Version shown in logs and the developer card.
APP_VERSION = "1.15.0"
APP_START_TIME = datetime.now(IRAN_TZ)

# Request headers — a mobile Chrome UA is the safest against bot heuristics.
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 "
                   "Chrome/124.0.0.0 Mobile Safari/537.36"),
    "Accept-Language": "fa-IR,fa;q=0.9,en;q=0.6",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

# `done` / `running` are now set only in `_finish_run` (after DB writes), so
# TERMINAL_STEPS stays empty. Kept for forward compatibility.
TERMINAL_STEPS = frozenset()

# `paused_reason` values used by the state machine.
EXPIRED_REASON = "expired"
DELIVERED_REASON = "delivered"

# Persian phrase patterns that identify a delivered parcel.
DELIVERED_PATTERNS = [
    "تحویل گیرنده گردیده",
    "تحویل به گیرنده",
    "تحویل داده شد",
    "تحویل گردید",
    "تحویل شد",
    "مرسوله تحویل",
]

# Persian phrase patterns that identify "out for delivery".
OUT_FOR_DELIVERY_PATTERNS = ["تحویل نامه رسان"]

# Column header labels on the results table — used to skip them when walking
# rows to determine the current date heading.
HEADER_LABELS = {"موقعیت", "ساعت", "شرح", "ردیف"}

# Standard ORDER BY clause for event queries (newest first).
EV_ORDER = "CAST(seq AS INTEGER) DESC, id DESC"

# Translation table for Persian text normalization (Arabic ye/kaf, ZWNJ).
_FA_MAP = str.maketrans({"ي": "ی", "ك": "ک", "\u200c": " "})


def norm(s: str) -> str:
    """Normalize Persian text (Arabic ye/kaf, ZWNJ, spaces) for matching."""
    return re.sub(r"\s+", " ", (s or "").translate(_FA_MAP)).strip()


# Flask application.
app = Flask(__name__)
app.config["JSON_AS_ASCII"] = False


# ═══════════════════════════════════════════════════════════════════════════
# DATABASE
# ═══════════════════════════════════════════════════════════════════════════

@contextmanager
def db():
    """Yield a SQLite connection; commit on success, roll back on error."""
    conn = __import__("sqlite3").connect(str(DB_PATH), timeout=30)
    conn.row_factory = __import__("sqlite3").Row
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
    """Create tables and indexes, and add columns missing from older databases."""
    with db() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript("""
        CREATE TABLE IF NOT EXISTS parcels (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tracking_number TEXT UNIQUE NOT NULL,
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
            courier_img TEXT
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
            parcel_id INTEGER,
            timestamp TEXT NOT NULL, step TEXT NOT NULL, message TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_events_parcel   ON events(parcel_id);
        CREATE INDEX IF NOT EXISTS idx_events_seen     ON events(first_seen);
        CREATE INDEX IF NOT EXISTS idx_runs_parcel     ON runs(parcel_id, id DESC);
        CREATE INDEX IF NOT EXISTS idx_logs_parcel     ON logs(parcel_id, id DESC);
        CREATE INDEX IF NOT EXISTS idx_logs_recent     ON logs(id DESC);
        """)
        # Forward-compatible schema migrations: add columns if missing.
        cols = {r[1] for r in c.execute("PRAGMA table_info(parcels)")}
        for name, ddl in (
            ("paused", "ALTER TABLE parcels ADD COLUMN paused INTEGER NOT NULL DEFAULT 0"),
            ("paused_reason", "ALTER TABLE parcels ADD COLUMN paused_reason TEXT"),
            ("delivered", "ALTER TABLE parcels ADD COLUMN delivered INTEGER NOT NULL DEFAULT 0"),
            ("delivered_at", "ALTER TABLE parcels ADD COLUMN delivered_at TEXT"),
            ("courier_name", "ALTER TABLE parcels ADD COLUMN courier_name TEXT"),
            ("courier_img", "ALTER TABLE parcels ADD COLUMN courier_img TEXT"),
        ):
            if name not in cols:
                c.execute(ddl)


def now_iso() -> str:
    """Current Iran time as an ISO 8601 string."""
    return datetime.now(IRAN_TZ).isoformat(timespec="seconds")


def log_db(pid: int, step: str, message: str):
    """Persist one log line; never raises."""
    try:
        with db() as c:
            c.execute(
                "INSERT INTO logs(parcel_id,timestamp,step,message) VALUES(?,?,?,?)",
                (pid, now_iso(), step, str(message)[:1000]),
            )
    except Exception:
        app.logger.exception("Could not persist log for parcel %s", pid)


def delete_parcel_cascade(c, pid: int) -> bool:
    """Delete a parcel and its related rows. Return False if not found."""
    if not c.execute("SELECT 1 FROM parcels WHERE id=?", (pid,)).fetchone():
        return False
    c.execute("DELETE FROM events WHERE parcel_id=?", (pid,))
    c.execute("DELETE FROM runs   WHERE parcel_id=?", (pid,))
    c.execute("DELETE FROM logs   WHERE parcel_id=?", (pid,))
    c.execute("DELETE FROM parcels WHERE id=?", (pid,))
    return True


def is_expired(row) -> bool:
    """True if the parcel is paused because Iran Post no longer has it."""
    try:
        return (row["paused_reason"] or "") == EXPIRED_REASON
    except (KeyError, IndexError, TypeError):
        return False


def is_delivered_row(row) -> bool:
    """True if the parcel row is marked delivered."""
    try:
        return bool(row["delivered"]) or (row["paused_reason"] or "") == DELIVERED_REASON
    except (KeyError, IndexError, TypeError):
        return False


def _add_months(dt: datetime, months: int) -> datetime:
    """Add calendar months to a datetime, clamping the day to the month length."""
    month = dt.month - 1 + months
    year = dt.year + month // 12
    month = month % 12 + 1
    leap = year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
    dim = [31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1]
    return dt.replace(year=year, month=month, day=min(dt.day, dim))


def is_delivery_expired(row, now: datetime | None = None) -> bool:
    """True if the parcel was delivered at least 6 calendar months ago."""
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
        ref = now or datetime.now(IRAN_TZ)
        return ref >= _add_months(t, 6)
    except Exception:
        return False


def group_by_day(events) -> list[dict]:
    """Group ordered events into [{date, events}] blocks."""
    days: list[dict] = []
    for e in events:
        d = dict(e)
        key = d.get("date_str") or "—"
        if not days or days[-1]["date"] != key:
            days.append({"date": key, "events": []})
        days[-1]["events"].append(d)
    return days


# ── Misc format helpers (used by the logs page) ────────────────────────────

def _fmt_bytes(n: int) -> str:
    """Human-readable byte size (e.g. '1.2 MB')."""
    f = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if f < 1024:
            return f"{int(f)} {unit}" if unit == "B" else f"{f:.1f} {unit}"
        f /= 1024
    return f"{f:.1f} TB"


def _fmt_duration(secs: float) -> str:
    """Human-readable duration (e.g. '2d 4h 7m')."""
    secs = int(max(0, secs))
    d, r = divmod(secs, 86400)
    h, r = divmod(r, 3600)
    m, s = divmod(r, 60)
    if d: return f"{d}d {h}h {m}m"
    if h: return f"{h}h {m}m"
    if m: return f"{m}m {s}s"
    return f"{s}s"


def _age_str(iso_ts: str | None, now: datetime) -> str:
    """Relative time string ('3m ago', '2d ago', ...)."""
    if not iso_ts:
        return "—"
    try:
        t = datetime.fromisoformat(iso_ts)
        if t.tzinfo is None:
            t = t.replace(tzinfo=IRAN_TZ)
        delta = (now - t).total_seconds()
    except Exception:
        return "—"
    if delta < 0:      return "just now"
    if delta < 60:     return f"{int(delta)}s ago"
    if delta < 3600:   return f"{int(delta/60)}m ago"
    if delta < 86400:  return f"{int(delta/3600)}h ago"
    return f"{int(delta/86400)}d ago"


# ═══════════════════════════════════════════════════════════════════════════
# IN-MEMORY STATE
# ═══════════════════════════════════════════════════════════════════════════

# Guards all mutations of the dicts/sets below.
STATE_LOCK = threading.RLock()


@dataclass
class RunState:
    """Live state of a single tracking run for one parcel."""
    steps: list[dict] = field(default_factory=list)
    running: bool = True
    done: bool = False


# pid → live run state (kept briefly after finish, then cleaned up).
RUNS: dict[int, RunState] = {}

# pids with a currently-executing tracking thread.
ACTIVE: set[int] = set()

# pid → Event that the worker waits on until the user submits a CAPTCHA.
CAPTCHA_EVENTS: dict[int, threading.Event] = {}

# pid → most-recently submitted 4-digit CAPTCHA code.
CAPTCHA_CODES: dict[int, str] = {}


def emit(pid: int, step: str, message: str, data: Any = None):
    """Record a progress step in memory and in the logs table."""
    stamp = datetime.now(IRAN_TZ).strftime("%H:%M:%S")
    item = {"step": step, "msg": str(message), "data": data, "t": stamp}
    with STATE_LOCK:
        state = RUNS.setdefault(pid, RunState())
        state.steps.append(item)
        if step in TERMINAL_STEPS:   # frozenset(), so never triggered here
            state.running = False
            state.done = True
    log_db(pid, step, message)


def get_state(pid: int) -> dict:
    """Return a copy of the live run state for a parcel."""
    with STATE_LOCK:
        state = RUNS.get(pid)
        if state is None:
            return {"running": False, "done": True, "steps": []}
        return {"running": state.running, "done": state.done, "steps": list(state.steps)}


def _terminal_reason(steps: list[dict]) -> str | None:
    """Derive terminal reason by scanning the WHOLE step history."""
    kinds = {s.get("step") for s in steps}
    if "delivered" in kinds:
        return "delivered"
    if "expired" in kinds:
        return "expired"
    if "error" in kinds:
        return "error"
    if "timeout" in kinds:
        return "timeout"
    if "captcha_wrong" in kinds:
        return "captcha_wrong"
    return None


def cleanup_state(pid: int, delay: int = 60):
    """Drop finished in-memory state after a delay."""
    def _cleanup():
        time.sleep(delay)
        with STATE_LOCK:
            if pid not in ACTIVE:
                RUNS.pop(pid, None)
                CAPTCHA_EVENTS.pop(pid, None)
                CAPTCHA_CODES.pop(pid, None)
    threading.Thread(target=_cleanup, daemon=True).start()


# ═══════════════════════════════════════════════════════════════════════════
# SCRAPING
# ═══════════════════════════════════════════════════════════════════════════

def clean_text(el) -> str:
    """Element text with whitespace collapsed."""
    return re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()


def _own_text(el) -> str:
    """Text of the element with any <a> children stripped (courier link)."""
    for a in el.find_all("a"):
        a.decompose()
    return clean_text(el)


def hidden_value(soup, name: str) -> str:
    """Value of a named input, or an empty string."""
    node = soup.find("input", {"name": name})
    return node.get("value", "") if node else ""


def has_results(soup) -> bool:
    """True if the page contains tracking rows."""
    panel = soup.find(id="pnlResult")
    return bool(panel and panel.select_one(".newrowdata, .newtddata"))


def _walk(nodes) -> tuple[list[dict], list[dict]]:
    """Walk a list of result-panel children and extract events + couriers."""
    events: list[dict] = []
    couriers: list[dict] = []
    current_date = None
    for child in nodes:
        classes = child.get("class", [])
        if "newrowdata" in classes:
            cells = [_own_text(x) for x in child.select(".newtddata")]
            if len(cells) >= 4:
                events.append({"date": current_date, "seq": cells[0],
                               "description": cells[1], "location": cells[2], "time": cells[3]})
        elif "moreinfo" in classes and events:
            # The "more info" block usually holds the courier's photo and name.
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
            # The date heading; skip if it's a column-header label.
            nested = child.select(".newtdheader")
            txt = clean_text(nested[0] if nested else child)
            if txt in HEADER_LABELS:
                continue
            current_date = txt
    return events, couriers


def parse_results(html: str) -> dict:
    """Extract events and courier details from a result page."""
    soup = BeautifulSoup(html, "html.parser")
    panel = soup.find(id="pnlResult")
    if not panel:
        return {"events": [], "couriers": []}

    # 1st pass: direct children (old layout). 2nd pass: document order (any nesting).
    for nodes in (panel.find_all(recursive=False),
                  panel.select(".newtdheader, .newrowdata, .moreinfo")):
        events, couriers = _walk(nodes)
        if events:
            break

    # Attach courier info to the matching events.
    for c in couriers:
        if 0 <= c["event_index"] < len(events):
            events[c["event_index"]]["courier_name"] = c["name"]
            events[c["event_index"]]["courier_img"] = c["img"]
    return {"events": events, "couriers": couriers}


def build_form(soup, number: str, code: str) -> dict:
    """Rebuild the POST from the page's real form, like a browser would."""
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
    else:  # fallback: LinkButton-style postback
        data["__EVENTTARGET"] = "btnSearch"
        data["__EVENTARGUMENT"] = ""
    return data


def dump_html(number: str, label: str, html: str) -> str:
    """Save a page to DEBUG_DIR, keeping the newest 20 dumps."""
    name = f"{label}_{number[-6:]}_{int(time.time())}.html"
    try:
        (DEBUG_DIR / name).write_text(html, encoding="utf-8")
        for old in sorted(DEBUG_DIR.glob("*.html"), key=lambda p: p.stat().st_mtime)[:-20]:
            old.unlink(missing_ok=True)
    except OSError:
        pass
    return name


def server_error(soup) -> str | None:
    """Return the site's visible error message, if any."""
    for sel in (".alert-danger", ".text-danger", ".field-validation-error",
                ".validation-summary-errors", "#lblError", "#lblMessage"):
        for node in soup.select(sel):
            text = clean_text(node)
            if 3 < len(text) < 500:
                return text
    return None


def is_delivered_event(desc: str) -> bool:
    """True if the description means the parcel was delivered."""
    n = norm(desc)
    return bool(n) and any(norm(p) in n for p in DELIVERED_PATTERNS)


def is_out_for_delivery_event(desc: str) -> bool:
    """True if the parcel is with the courier."""
    n = norm(desc)
    return bool(n) and any(norm(p) in n for p in OUT_FOR_DELIVERY_PATTERNS)


def request_page(session, url, **kwargs):
    """GET with timeouts; raise on HTTP errors."""
    r = session.get(url, timeout=REQUEST_TIMEOUT, **kwargs)
    r.raise_for_status()
    return r


def download_courier_img(session, url_path: str, number: str) -> str | None:
    """Save the courier photo and return its filename, or None."""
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
    """Move a correct CAPTCHA to solved/, or delete it on failure/timeout."""
    try:
        if code and path.exists():
            path.replace(SOLVED_DIR / f"{path.stem}_{code}{path.suffix}")
        else:
            path.unlink(missing_ok=True)
    except OSError:
        pass


def track_parcel(pid: int, number: str) -> dict | None:
    """Run one tracking attempt, waiting for a manual CAPTCHA. None on failure."""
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

        if has_results(result_soup):  # results first, expiry check second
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
    """Parse the final result page, detect delivery, and emit terminal steps."""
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
    """Insert or update events; return the number of new ones."""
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


def _begin_run(pid: int) -> bool:
    """Try to claim the ACTIVE slot for a parcel. False if already running."""
    with STATE_LOCK:
        if pid in ACTIVE:
            return False
        ACTIVE.add(pid)
        RUNS[pid] = RunState()
        return True


def _finish_run(pid: int):
    """Release the ACTIVE slot and mark the run as done."""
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
    """Map the most severe step in a run to a paused_reason string."""
    kinds = {s["step"] for s in steps}
    if "expired" in kinds:
        return EXPIRED_REASON
    if "timeout" in kinds:
        return "captcha timeout"
    if "captcha_wrong" in kinds:
        return "wrong captcha"
    return "tracking failed"


def run_tracking(pid: int, number: str):
    """Worker: track one parcel and store the outcome."""
    if not _begin_run(pid):
        return

    started = now_iso()
    success, error, count = 0, None, 0
    try:
        emit(pid, "start", "فرآیند رهگیری آغاز شد.")
        result = track_parcel(pid, number)
        finished = now_iso()

        if result is not None:
            events = result["events"]
            count = save_events(pid, events)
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


def start_tracking(pid: int, number: str):
    """Run run_tracking in a daemon thread."""
    threading.Thread(
        target=run_tracking, args=(pid, number),
        daemon=True, name=f"parcel-{pid}",
    ).start()


# ═══════════════════════════════════════════════════════════════════════════
# SCHEDULER
# ═══════════════════════════════════════════════════════════════════════════

scheduler = BackgroundScheduler(timezone=IRAN_TZ, daemon=True)


def hourly_job():
    """Start tracking every parcel that is not paused."""
    app.logger.info("Hourly tracking scheduler started")
    with db() as c:
        rows = c.execute(
            "SELECT id,tracking_number FROM parcels "
            "WHERE COALESCE(paused,0)=0 "
            "AND COALESCE(paused_reason,'') NOT IN (?, ?)",
            (EXPIRED_REASON, DELIVERED_REASON),
        ).fetchall()
    for row in rows:
        with STATE_LOCK:
            if row["id"] in ACTIVE:
                continue
        start_tracking(row["id"], row["tracking_number"])


# ═══════════════════════════════════════════════════════════════════════════
# TEMPLATES
# ═══════════════════════════════════════════════════════════════════════════
#
# All HTML/CSS/JS is embedded as raw strings and loaded via Jinja's
# DictLoader. This keeps the project a single-file deploy for Termux.
#
# Design notes:
# - RTL layout, Post.ir color palette
# - Three theme modes (auto / light / dark) persisted in localStorage
# - Live progress polling via /api/status/<pid> and /api/active_status
# - Delivery modal with day-grouped history
# - CAPTCHA box with a live countdown timer

BASE = r'''<!doctype html><html lang="fa" dir="rtl" data-theme="auto"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>{{ title or 'رهگیری مرسولات پستی' }}</title>
<link rel="preconnect" href="https://cdn.jsdelivr.net">
<link href="https://cdn.jsdelivr.net/gh/rastikerdar/vazirmatn@v33.003/Vazirmatn-font-face.css" rel="stylesheet">
<style>
/* ═══════════════════════ POST.IR THEME ═══════════════════════ */
:root{
  --post-navy:#08317d;
  --post-navy-2:#0b3f9c;
  --post-blue:#0077cc;
  --post-blue-2:#00aaff;
  --post-yellow:#ffc107;
  --post-yellow-2:#e0a800;
  --post-red:#dc3545;
  --post-green:#198754;
  --post-bg:#f0f3f8;
  --post-bg-2:#e6ecf5;
  --post-card:#ffffff;
  --post-ink:#0f1f3a;
  --post-muted:#5b6b85;
  --post-line:#dde5f0;
  --post-shadow:0 1px 3px rgba(8,49,125,.08),0 4px 16px rgba(8,49,125,.06);
  --post-shadow-lg:0 4px 8px rgba(8,49,125,.10),0 12px 40px rgba(8,49,125,.12);
  --post-radius:12px;
  --post-radius-sm:8px;
  --post-mono:"JetBrains Mono","SF Mono",Menlo,monospace;
}
html[data-theme="dark"], html[data-theme="auto"]{ }
@media (prefers-color-scheme: dark){
  html[data-theme="auto"]{
    --post-navy:#0d1a33;
    --post-navy-2:#132347;
    --post-blue:#2b8ce0;
    --post-blue-2:#4fa6f5;
    --post-bg:#0a1120;
    --post-bg-2:#101a2e;
    --post-card:#141f36;
    --post-ink:#e6edf7;
    --post-muted:#8fa1bd;
    --post-line:#1f2d47;
    --post-shadow:0 1px 3px rgba(0,0,0,.5),0 4px 16px rgba(0,0,0,.4);
    --post-shadow-lg:0 4px 8px rgba(0,0,0,.6),0 12px 40px rgba(0,0,0,.5);
  }
}
html[data-theme="dark"]{
  --post-navy:#0d1a33;
  --post-navy-2:#132347;
  --post-blue:#2b8ce0;
  --post-blue-2:#4fa6f5;
  --post-bg:#0a1120;
  --post-bg-2:#101a2e;
  --post-card:#141f36;
  --post-ink:#e6edf7;
  --post-muted:#8fa1bd;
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
  transition:background .3s ease,color .3s ease;
}
.container{max-width:1280px;margin-inline:auto;padding:0 16px}
.ltr{direction:ltr;text-align:left;font-family:var(--post-mono)}
.muted{color:var(--post-muted);font-size:.85rem}

/* NAVBAR */
.navbar{
  position:sticky;top:0;z-index:100;
  background:linear-gradient(135deg,var(--post-navy),var(--post-navy-2));
  backdrop-filter:blur(12px);
  border-bottom:1px solid rgba(255,255,255,.08);
  box-shadow:0 2px 12px rgba(0,0,0,.15);
  padding:10px 0;
}
.navbar .container{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.brand{
  color:#fff;font-weight:800;font-size:1.1rem;text-decoration:none;
  display:flex;align-items:center;gap:10px;letter-spacing:.01em;
}
.brand-logo{
  background:var(--post-yellow);color:var(--post-navy);
  width:38px;height:38px;border-radius:10px;
  display:grid;place-items:center;font-size:1.2rem;
  box-shadow:0 2px 8px rgba(255,193,7,.35);
}
.brand small{display:block;font-weight:400;font-size:.7rem;opacity:.75}
.nav-actions{display:flex;gap:8px;align-items:center}

/* THEME TOGGLE */
.theme-toggle{
  background:rgba(255,255,255,.12);color:#fff;border:1px solid rgba(255,255,255,.2);
  width:38px;height:38px;border-radius:10px;cursor:pointer;
  display:grid;place-items:center;font-size:1.05rem;
  transition:background .15s,transform .1s;
}
.theme-toggle:hover{background:rgba(255,255,255,.2)}
.theme-toggle:active{transform:scale(.94)}
html[data-theme="light"] .theme-icon-dark{display:none}
html[data-theme="dark"] .theme-icon-light{display:none}
@media(prefers-color-scheme:dark){
  html[data-theme="auto"] .theme-icon-light{display:none}
}
@media(prefers-color-scheme:light){
  html[data-theme="auto"] .theme-icon-dark{display:none}
}

/* BUTTONS */
.btn{
  display:inline-flex;align-items:center;justify-content:center;gap:6px;
  border-radius:var(--post-radius-sm);font-weight:600;font-size:.92rem;
  padding:9px 16px;border:1px solid transparent;cursor:pointer;
  font-family:inherit;text-decoration:none;
  transition:transform .08s ease,background .15s ease,box-shadow .15s ease;
  white-space:nowrap;
}
.btn:active{transform:scale(.97)}
.btn:disabled{opacity:.55;cursor:not-allowed;transform:none}
.btn-primary{
  background:linear-gradient(135deg,var(--post-blue),var(--post-blue-2));
  color:#fff;
}
.btn-primary:hover:not(:disabled){filter:brightness(1.08);box-shadow:0 6px 16px rgba(0,119,204,.35)}
.btn-success{background:var(--post-green);color:#fff}
.btn-success:hover:not(:disabled){filter:brightness(1.1)}
.btn-warning{background:linear-gradient(135deg,var(--post-yellow),var(--post-yellow-2));color:var(--post-navy)}
.btn-warning:hover:not(:disabled){filter:brightness(1.06)}
.btn-outline{background:transparent;color:var(--post-muted);border-color:var(--post-line)}
.btn-outline:hover:not(:disabled){color:var(--post-ink);border-color:var(--post-muted)}
.btn-danger-ghost{background:transparent;color:var(--post-red);border-color:color-mix(in srgb,var(--post-red) 40%,transparent)}
.btn-danger-ghost:hover:not(:disabled){background:color-mix(in srgb,var(--post-red) 8%,transparent)}
.btn-ghost-light{background:transparent;color:#fff;border:1px solid rgba(255,255,255,.4)}
.btn-ghost-light:hover{background:rgba(255,255,255,.12)}
.btn-sm{padding:6px 12px;font-size:.82rem}

/* FORM */
.form-control{
  width:100%;padding:11px 14px;
  border-radius:var(--post-radius-sm);
  border:1px solid var(--post-line);
  background:var(--post-bg-2);color:var(--post-ink);
  font-family:inherit;font-size:.95rem;
  transition:border .15s,box-shadow .15s,background .15s;
}
.form-control:focus{
  outline:none;border-color:var(--post-blue);
  background:var(--post-card);
  box-shadow:0 0 0 4px color-mix(in srgb,var(--post-blue) 18%,transparent);
}
label.lbl{display:block;margin-bottom:6px;font-size:.85rem;color:var(--post-muted);font-weight:600}

/* CARD */
.card{
  background:var(--post-card);
  border:1px solid var(--post-line);
  border-radius:var(--post-radius);
  box-shadow:var(--post-shadow);
  padding:20px;
  transition:box-shadow .2s ease,transform .15s ease,background .3s ease,border-color .3s ease;
}
.card:hover{box-shadow:var(--post-shadow-lg)}
.card h5,.card h6{margin:0 0 14px;color:var(--post-navy)}
html[data-theme="dark"] .card h5,html[data-theme="dark"] .card h6{color:var(--post-blue-2)}
@media(prefers-color-scheme:dark){html[data-theme="auto"] .card h5,html[data-theme="auto"] .card h6{color:var(--post-blue-2)}}

/* BADGE */
.badge{
  display:inline-flex;align-items:center;gap:4px;
  padding:.28rem .6rem;border-radius:6px;
  font-weight:700;font-size:.74rem;line-height:1;
}
.badge-info{background:var(--post-blue);color:#fff}
.badge-success{background:var(--post-green);color:#fff}
.badge-warning{background:var(--post-yellow);color:var(--post-navy)}
.badge-danger{background:var(--post-red);color:#fff}
.badge-muted{background:var(--post-muted);color:#fff}
.badge-delivered{background:linear-gradient(135deg,#16a34a,#22c55e);color:#fff;box-shadow:0 2px 8px rgba(22,163,74,.35)}
.badge-purple{background:#7c3aed;color:#fff}
.badge-cyan{background:#0891b2;color:#fff}

/* ALERTS */
.alert{padding:12px 14px;border-radius:var(--post-radius-sm);border:1px solid transparent;font-size:.88rem;line-height:1.6}
.alert-info{background:color-mix(in srgb,var(--post-blue) 8%,var(--post-card));color:var(--post-ink);border-color:color-mix(in srgb,var(--post-blue) 30%,var(--post-line))}
.alert-warning{background:color-mix(in srgb,var(--post-yellow) 12%,var(--post-card));color:var(--post-ink);border-color:color-mix(in srgb,var(--post-yellow) 35%,var(--post-line))}
.alert-success{background:color-mix(in srgb,var(--post-green) 10%,var(--post-card));color:var(--post-ink);border-color:color-mix(in srgb,var(--post-green) 35%,var(--post-line))}
.alert-danger{background:color-mix(in srgb,var(--post-red) 10%,var(--post-card));color:var(--post-ink);border-color:color-mix(in srgb,var(--post-red) 35%,var(--post-line))}

/* LAYOUT */
.row{display:grid;gap:16px}
@media(min-width:992px){ .row.cols-4-8{grid-template-columns:1fr 2fr} .row.cols-8-4{grid-template-columns:2fr 1fr} }
.flex{display:flex}.flex-between{justify-content:space-between}.flex-wrap{flex-wrap:wrap}
.gap-2{gap:8px}.gap-3{gap:16px}.items-center{align-items:center}
.mt-2{margin-top:8px}.mt-3{margin-top:16px}.mb-2{margin-bottom:8px}.mb-3{margin-bottom:16px}
.w-100{width:100%}
.grid{display:grid;gap:16px;grid-template-columns:repeat(auto-fill,minmax(340px,1fr))}

/* PARCEL CARD */
.parcel-head{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap}
.num{font-family:var(--post-mono);font-weight:700;letter-spacing:.02em;font-size:.93rem;direction:ltr;color:var(--post-navy)}
html[data-theme="dark"] .num{color:var(--post-blue-2)}
@media(prefers-color-scheme:dark){html[data-theme="auto"] .num{color:var(--post-blue-2)}}
.actions{display:flex;gap:6px;flex-wrap:wrap;align-items:center}

/* DELIVERED HERO */
.delivered-hero{
  display:flex;gap:16px;align-items:center;
  padding:14px 16px;margin-top:12px;
  background:linear-gradient(135deg,
    color-mix(in srgb,var(--post-green) 8%,var(--post-card)),
    color-mix(in srgb,var(--post-green) 3%,var(--post-card)));
  border:1px solid color-mix(in srgb,var(--post-green) 30%,var(--post-line));
  border-radius:var(--post-radius-sm);
}
.delivered-hero.out{
  background:linear-gradient(135deg,color-mix(in srgb,var(--post-blue) 9%,var(--post-card)),color-mix(in srgb,var(--post-blue) 3%,var(--post-card)));
  border-color:color-mix(in srgb,var(--post-blue) 35%,var(--post-line))}
.delivered-hero.out .title{color:var(--post-blue)}
.delivered-hero.out .courier-photo{border-color:var(--post-blue);box-shadow:0 2px 8px rgba(0,119,204,.25)}
.courier-photo{
  width:72px;height:72px;border-radius:50%;object-fit:cover;
  border:3px solid var(--post-green);background:var(--post-bg-2);
  box-shadow:0 2px 8px rgba(22,163,74,.25);
  flex-shrink:0;
}
.courier-photo-placeholder{
  width:72px;height:72px;border-radius:50%;
  background:var(--post-bg-2);border:3px solid var(--post-line);
  display:grid;place-items:center;font-size:1.8rem;color:var(--post-muted);
  flex-shrink:0;
}
.delivered-hero .info{flex:1;min-width:0}
.delivered-hero .title{font-weight:800;color:var(--post-green);font-size:.95rem;margin-bottom:4px}
.delivered-hero .name{font-weight:700;color:var(--post-ink);font-size:1rem}
.delivered-hero .meta{font-size:.78rem;color:var(--post-muted);margin-top:4px}

/* EXPIRED HERO */
.expired-hero{
  padding:12px 14px;margin-top:12px;
  background:color-mix(in srgb,var(--post-muted) 8%,var(--post-card));
  border:1px solid var(--post-line);border-radius:var(--post-radius-sm);
  font-size:.84rem;color:var(--post-muted);
}

/* TIMELINE */
.timeline{position:relative;padding-right:22px;margin-bottom:18px}
.timeline::before{content:"";position:absolute;right:6px;top:8px;bottom:-18px;width:2px;
  background:linear-gradient(to bottom,var(--post-blue),transparent)}
.timeline:last-child::before{display:none}
.timeline::after{content:"";position:absolute;right:0;top:6px;width:14px;height:14px;
  border-radius:50%;background:var(--post-blue);box-shadow:0 0 0 4px var(--post-card)}
.timeline.is-delivered::after{background:var(--post-green);box-shadow:0 0 0 4px var(--post-card),0 0 0 8px color-mix(in srgb,var(--post-green) 25%,transparent)}
.timeline .bubble{background:var(--post-bg-2);border-radius:var(--post-radius-sm);padding:10px 14px;margin-top:6px}
.timeline b{color:var(--post-ink)}
.timeline .lbl{display:block;font-size:.75rem;color:var(--post-muted);margin-top:4px}

/* CAPTCHA */
.captcha-box{
  border:1px dashed color-mix(in srgb,var(--post-yellow) 50%,var(--post-line));
  background:color-mix(in srgb,var(--post-yellow) 6%,var(--post-card));
  border-radius:var(--post-radius-sm);
  padding:14px;margin-top:12px;
}
.captcha-box img{max-height:64px;border-radius:6px;display:block;border:1px solid var(--post-line);background:#fff}
.captcha-row{display:flex;gap:8px;margin-top:10px;align-items:center;flex-wrap:wrap}
.captcha-row .form-control{max-width:150px;text-align:center;letter-spacing:.4em;font-family:var(--post-mono);font-weight:800;font-size:1.1rem}
.timer{font-family:var(--post-mono);color:var(--post-red);font-weight:800;font-size:.82rem}

/* STEPPER */
.stepper{display:flex;gap:6px;margin-top:12px;flex-wrap:wrap}
.stepper .dot{flex:1;height:5px;border-radius:3px;background:var(--post-line);transition:background .3s}
.stepper .dot.done{background:var(--post-green)}
.stepper .dot.active{background:linear-gradient(90deg,var(--post-blue),var(--post-blue-2));animation:pulse 1.4s ease infinite}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.55}}

/* LOG PANEL */
.log{
  background:#0a1424;color:#cfe0ff;
  border-radius:var(--post-radius-sm);padding:14px;
  max-height:320px;overflow:auto;
  direction:ltr;text-align:left;
  font:12px/1.7 var(--post-mono);
  border:1px solid rgba(255,255,255,.06);
}
.log .line{display:block;padding:3px 0;border-bottom:1px dashed rgba(255,255,255,.05)}
.log .line:last-child{border-bottom:0}
.log .ts{color:#60a5fa;margin-left:4px}

/* SPINNER */
.spinner{width:14px;height:14px;border:2px solid rgba(255,255,255,.3);
  border-top-color:#fff;border-radius:50%;
  animation:spin .8s linear infinite;display:inline-block}
.spinner.dark{border-color:rgba(0,0,0,.15);border-top-color:var(--post-ink)}
@keyframes spin{to{transform:rotate(360deg)}}

/* TOAST */
.toast-wrap{position:fixed;bottom:20px;left:20px;display:flex;flex-direction:column;gap:10px;z-index:9999}
.toast{
  background:var(--post-navy);color:#fff;padding:12px 18px;border-radius:12px;
  box-shadow:0 12px 40px rgba(0,0,0,.3);animation:slideIn .3s ease;
  max-width:340px;font-size:.9rem;
}
.toast.ok{background:var(--post-green)}
.toast.err{background:var(--post-red)}
@keyframes slideIn{from{transform:translateY(20px);opacity:0}to{transform:translateY(0);opacity:1}}

/* EMPTY STATE */
.empty{text-align:center;padding:48px 24px}
.empty .icon{font-size:3rem;margin-bottom:10px;opacity:.6}

/* TABLE */
.table-wrap{overflow:auto;border-radius:var(--post-radius)}
table.tb{width:100%;border-collapse:collapse;font-size:.84rem;background:var(--post-card)}
table.tb thead th{background:var(--post-bg-2);color:var(--post-navy);text-align:left;padding:12px;font-weight:700;border-bottom:1px solid var(--post-line)}
html[data-theme="dark"] table.tb thead th{color:var(--post-blue-2)}
@media(prefers-color-scheme:dark){html[data-theme="auto"] table.tb thead th{color:var(--post-blue-2)}}
table.tb tbody td{padding:10px 12px;border-bottom:1px solid var(--post-line);vertical-align:top}
table.tb tbody tr:hover{background:color-mix(in srgb,var(--post-blue) 4%,transparent)}
table.tb code{background:var(--post-bg-2);padding:2px 6px;border-radius:4px;font-family:var(--post-mono);font-size:.78rem}
a.debug-link{color:#fbbf24;font-family:var(--post-mono);font-size:.78rem;text-decoration:none;border-bottom:1px dashed #fbbf24}
a.debug-link:hover{color:#fcd34d}

/* STAT CARDS (logs page) */
.stat{position:relative;overflow:hidden}
.stat .stat-label{color:var(--post-muted);font-size:.8rem;font-weight:600;margin-bottom:6px}
.stat .stat-value{font-size:1.7rem;font-weight:800;line-height:1.1}
.stat.blue  .stat-value{color:var(--post-blue)}
.stat.red   .stat-value{color:var(--post-red)}
.stat.green .stat-value{color:var(--post-green)}
.stat.gray  .stat-value{color:var(--post-muted);font-size:1.15rem}
.stat .stat-sub{font-size:.72rem;color:var(--post-muted);margin-top:4px}

/* PAGE FOOTER */
.page-footer{margin-top:40px;padding:24px 0;border-top:1px solid var(--post-line);text-align:center;color:var(--post-muted);font-size:.8rem}
.page-footer a{color:var(--post-blue);text-decoration:none}

[hidden]{display:none!important}

/* day-grouped events */
.day-group{margin-bottom:18px}
.day-head{display:flex;justify-content:space-between;align-items:center;padding:8px 12px;
  border-radius:var(--post-radius-sm);color:#fff;font-weight:700;font-size:.9rem;
  background:linear-gradient(135deg,var(--post-navy),var(--post-navy-2))}
.day-head .muted{color:rgba(255,255,255,.75)}
.day-event{display:flex;gap:12px;padding:10px 12px;border-bottom:1px solid var(--post-line)}
.day-event:last-child{border-bottom:0}
.ev-time{font-family:var(--post-mono);color:var(--post-blue);font-weight:700;font-size:.85rem;
  white-space:nowrap;direction:ltr;min-width:48px}
.ev-body{flex:1;min-width:0}
.ev-body .lbl{display:block;font-size:.75rem;color:var(--post-muted);margin-top:4px}

/* modal */
.modal-backdrop{position:fixed;inset:0;z-index:1000;display:grid;place-items:center;padding:16px;
  background:rgba(5,12,28,.6);backdrop-filter:blur(4px)}
.modal-card{position:relative;width:100%;max-width:520px;max-height:88vh;overflow:auto;
  background:var(--post-card);border:1px solid var(--post-line);border-radius:var(--post-radius);
  box-shadow:var(--post-shadow-lg);padding:22px}
.modal-close{position:absolute;top:10px;left:10px;border:0;background:var(--post-bg-2);
  color:var(--post-ink);width:32px;height:32px;border-radius:8px;cursor:pointer}
.delivered-hero.clickable{cursor:pointer}

@media(max-width:640px){
  .card{padding:16px}
  .grid{grid-template-columns:1fr}
  .courier-photo,.courier-photo-placeholder{width:56px;height:56px}
}
</style></head><body>
<nav class="navbar"><div class="container">
  <a class="brand" href="/">
    <span class="brand-logo">📮</span>
    <span>رهگیری مرسولات پستی<small>سامانه شخصی</small></span>
  </a>
  <div class="nav-actions">
    <a class="btn btn-sm btn-ghost-light" href="/logs">📋 لاگ‌ها</a>
    <button class="theme-toggle" id="themeToggle" aria-label="تغییر حالت نمایش">
      <span class="theme-icon-light">☀️</span>
      <span class="theme-icon-dark">🌙</span>
    </button>
  </div>
</div></nav>
<main class="container" style="padding-top:24px;padding-bottom:40px">{% block content %}{% endblock %}</main>
<footer class="page-footer">
  <div>سامانه شخصی رهگیری مرسولات — ساخته‌شده با ❤️ در Termux</div>
  <div style="margin-top:6px">اطلاعات از <a href="https://tracking.post.ir" target="_blank" rel="noopener">tracking.post.ir</a> دریافت می‌شود</div>
</footer>
<div class="toast-wrap" id="toasts"></div>
<script>
// ── Theme manager ───────────────────────────────────────────────
(function(){
  const KEY = 'post-tracker-theme';
  const html = document.documentElement;
  const saved = localStorage.getItem(KEY);
  if (saved) html.setAttribute('data-theme', saved);
  const btn = document.getElementById('themeToggle');
  btn.addEventListener('click', () => {
    const cur = html.getAttribute('data-theme');
    let next;
    if (cur === 'auto') {
      next = matchMedia('(prefers-color-scheme: dark)').matches ? 'light' : 'dark';
    } else {
      next = cur === 'dark' ? 'light' : 'dark';
    }
    html.setAttribute('data-theme', next);
    localStorage.setItem(KEY, next);
  });
})();

// ── Helpers ─────────────────────────────────────────────────────
window.toast = (msg, kind='') => {
  const w = document.getElementById('toasts');
  const t = document.createElement('div');
  t.className = 'toast ' + kind;
  t.textContent = msg;
  w.appendChild(t);
  setTimeout(() => { t.style.opacity = 0; t.style.transform = 'translateY(20px)'; }, 3800);
  setTimeout(() => t.remove(), 4200);
};
window.api = async (url, opts={}) => {
  const r = await fetch(url, opts);
  let j = {}; try { j = await r.json(); } catch {}
  if (!r.ok) throw new Error(j.error || ('HTTP ' + r.status));
  return j;
};
</script>{% block scripts %}{% endblock %}</body></html>'''

INDEX = r'''{% extends "base" %}{% block content %}
<div class="row cols-4-8" style="margin-bottom:16px">
  <div>
    <div class="card">
      <h5>➕ افزودن مرسوله جدید</h5>
      <form id="addForm" style="display:grid;gap:12px">
        <div>
          <label class="lbl">شماره مرسوله (۱۳، ۱۴ یا ۲۴ رقم)</label>
          <input class="form-control ltr" name="tracking_number" pattern="[0-9]{13,24}" required inputmode="numeric" placeholder="مثلاً 12345678901234567890">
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
          <div class="parcel-head">
            <div>
              <div class="num">{{p.tracking_number}}</div>
              <div class="flex gap-2 mt-2 flex-wrap">
                {% if p.label %}<span class="badge badge-info">{{p.label}}</span>{% endif %}
                {% if delivered %}
                  <span class="badge badge-delivered">✓ تحویل شد</span>
                  {% if p.delivered_expired %}
                    <span class="badge badge-muted" title="بیش از ۶ ماه از تاریخ تحویل گذشته است">⏱ منقضی (بیش از ۶ ماه)</span>
                  {% endif %}
                {% elif expired %}
                  <span class="badge badge-muted">⏱ منقضی</span>
                {% elif p.paused %}
                  <span class="badge badge-warning">⏸ متوقف</span>
                {% else %}
                  <span class="badge badge-success">فعال</span>
                {% endif %}
              </div>
            </div>
            <div class="actions">
              {% if delivered %}
                <span class="badge badge-delivered">✓ تحویل به گیرنده</span>
              {% elif expired %}
                <span class="badge badge-muted">منقضی (بیش از ۶ ماه)</span>
              {% else %}
                <button class="btn btn-sm btn-primary track" data-id="{{p.id}}">رهگیری</button>
                <a class="btn btn-sm btn-outline" href="/parcel/{{p.id}}">جزئیات</a>
              {% endif %}
              <button class="btn btn-sm btn-danger-ghost delete" data-id="{{p.id}}">حذف</button>
            </div>
          </div>

          {% if delivered %}
            <div class="delivered-hero clickable" data-id="{{p.id}}" title="مشاهده جزئیات تحویل">
              {% if p.courier_img %}
                <img class="courier-photo" src="/couriers/{{ p.courier_img }}" alt="{{ p.courier_name or 'نامه‌رسان' }}" loading="lazy">
              {% else %}
                <div class="courier-photo-placeholder">👤</div>
              {% endif %}
              <div class="info">
                <div class="title">✓ مرسوله تحویل گیرنده شده است</div>
                {% if p.courier_name %}<div class="name">{{ p.courier_name }}</div>{% endif %}
                <div class="meta">تحویل در {{ p.delivered_at[:16] if p.delivered_at else (p.last_success[:16] if p.last_success else '—') }}</div>
                {% if p.delivered_expired %}
                  <div class="meta" style="color:var(--post-muted);opacity:.85;margin-top:4px">
                    ⏱ بیش از ۶ ماه از تحویل گذشته — اطلاعات ممکن است در سامانه پست منقضی شده باشد.
                  </div>
                {% endif %}
              </div>
            </div>
          {% elif expired %}
            <div class="expired-hero">
              این مرسوله بیش از ۶ ماه پیش ثبت شده و از سامانه پست قابل رهگیری نیست.
            </div>
          {% else %}
            {% if p.courier_name or p.courier_img %}
            <div class="delivered-hero out">
              {% if p.courier_img %}
                <img class="courier-photo" src="/couriers/{{ p.courier_img }}" alt="{{ p.courier_name or 'نامه‌رسان' }}" loading="lazy">
              {% else %}
                <div class="courier-photo-placeholder">👤</div>
              {% endif %}
              <div class="info">
                <div class="title">🛵 مرسوله در دست نامه‌رسان است</div>
                {% if p.courier_name %}<div class="name">{{ p.courier_name }}</div>{% endif %}
                <div class="meta">{{ p.last_date or '' }}</div>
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
            <div class="muted mt-3">
              آخرین بررسی: {{p.last_checked or 'هرگز'}}
              {% if p.last_desc %}<div style="margin-top:6px">آخرین وضعیت: <b>{{p.last_desc}}</b> <span class="muted">({{p.last_date or ''}})</span></div>{% endif %}
            </div>
          {% endif %}
        </div>
      {% endfor %}
      </div>
    {% else %}
      <div class="card empty">
        <div class="icon">📭</div>
        <p class="muted">هنوز مرسوله‌ای اضافه نشده است.</p>
      </div>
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
const esc = s => String(s ?? '').replace(/[&<>"']/g, c =>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

/* ── Add / delete / track / captcha ───────────────────────── */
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
  b.disabled = true;
  b.innerHTML = '<span class="spinner"></span> شروع';
  try { await api('/api/parcels/' + b.dataset.id + '/track', {method:'POST'}); poll(); }
  catch (e) { toast(e.message, 'err'); b.disabled = false; b.textContent = 'رهگیری'; }
});

document.querySelectorAll('.submit').forEach(b => b.onclick = async () => {
  const id = b.dataset.id;
  const code = document.getElementById('code'+id).value.trim();
  if (!/^\d{4}$/.test(code)) { toast('کد باید چهار رقم باشد', 'err'); return; }
  b.disabled = true;
  try {
    await api('/api/parcels/' + id + '/captcha', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({code})
    });
    document.getElementById('cap'+id).hidden = true;
    toast('کد ارسال شد', 'ok');
  } catch (e) { toast(e.message, 'err'); }
  finally { b.disabled = false; }
});

/* ── Delivery popup ───────────────────────────────────────── */
const modal = document.getElementById('dlvModal');
const modalBody = document.getElementById('dlvBody');
let reloadOnClose = false;

function closeModal() {
  modal.hidden = true;
  if (reloadOnClose) location.reload();
}
document.getElementById('dlvClose').onclick = closeModal;
modal.addEventListener('click', e => { if (e.target === modal) closeModal(); });
document.addEventListener('keydown', e => { if (e.key === 'Escape' && !modal.hidden) closeModal(); });

async function openDelivery(id, fresh = false) {
  try {
    const d = await api('/api/parcels/' + id + '/delivery');
    reloadOnClose = fresh;
    const photo = d.courier_img
      ? `<img class="courier-photo" src="/couriers/${encodeURIComponent(d.courier_img)}" alt="">`
      : `<div class="courier-photo-placeholder">👤</div>`;
    const days = (d.days || []).map(day => `
      <div class="day-group">
        <div class="day-head"><span>📆 ${esc(day.date)}</span><span class="muted">${day.events.length} رویداد</span></div>
        ${day.events.map(e => `
          <div class="day-event">
            <div class="ev-time">${esc(e.time_str || '—')}</div>
            <div class="ev-body"><b>${esc(e.description)}</b>
              ${e.location ? `<span class="lbl">📍 ${esc(e.location)}</span>` : ''}</div>
          </div>`).join('')}
      </div>`).join('');
    modalBody.innerHTML = `
      <div class="delivered-hero" style="margin-top:0">
        ${photo}
        <div class="info">
          <div class="title">✓ مرسوله تحویل گیرنده شده است</div>
          ${d.courier_name ? `<div class="name">نامه‌رسان: ${esc(d.courier_name)}</div>` : ''}
          <div class="meta">تحویل در ${esc((d.delivered_at || '—').slice(0, 16).replace('T', ' '))}</div>
        </div>
      </div>
      <div class="mt-3"><span class="num">${esc(d.tracking_number)}</span>
        ${d.label ? `<span class="badge badge-info">${esc(d.label)}</span>` : ''}</div>
      <h6 class="mt-3">📅 تاریخچه رویدادها</h6>${days || '<p class="muted">رویدادی ثبت نشده است.</p>'}`;
    modal.hidden = false;
  } catch (e) { toast(e.message, 'err'); if (fresh) location.reload(); }
}
document.querySelectorAll('.delivered-hero.clickable')
  .forEach(el => el.onclick = () => openDelivery(el.dataset.id));

// coming from the detail page right after delivery
const q = new URLSearchParams(location.search).get('delivered');
if (q) { history.replaceState(null, '', '/'); openDelivery(q); }

/* ── Live status polling ──────────────────────────────────── */
const STEP_ORDER = ['loading','captcha','waiting_captcha','submit','loaded','end'];
const timers = {};
const active = new Set();   // runs seen in progress during THIS page visit

function updateStepper(id, latest) {
  const st = document.getElementById('stepper'+id);
  if (!st) return;
  st.hidden = false;
  const idx = STEP_ORDER.indexOf(latest);
  st.querySelectorAll('.dot').forEach(d => {
    const i = STEP_ORDER.indexOf(d.dataset.step);
    d.classList.toggle('done', i < idx);
    d.classList.toggle('active', d.dataset.step === latest);
  });
}

async function poll() {
  let all;
  try { all = await api('/api/active_status'); } catch { return; }

  for (const [id, s] of Object.entries(all)) {
    const box = document.getElementById('status'+id);
    const cap = document.getElementById('cap'+id);
    const track = document.querySelector(`.track[data-id="${id}"]`);
    if (!box) continue;

    /* ── finished ── */
    if (s.done) {
      if (!active.has(id)) continue;          // finished before this page loaded
      active.delete(id);
      box.hidden = true; if (cap) cap.hidden = true;
      if (timers[id]) { clearInterval(timers[id]); delete timers[id]; }

      if (s.terminal === 'delivered') {
        await openDelivery(id, true);         // popup; page reloads when closed
      } else if (s.terminal) {                // expired / error / timeout / captcha_wrong
        toast(s.latest_msg || 'رهگیری ناموفق بود.', 'err');
        setTimeout(() => location.reload(), 2500);
      } else {
        toast('رهگیری انجام شد', 'ok');
        setTimeout(() => location.reload(), 800);
      }
      continue;
    }

    /* ── in progress ── */
    active.add(id);
    box.hidden = false;
    box.className = 'alert mt-3 mb-2 ' + (s.latest_step === 'waiting_captcha' ? 'alert-warning' : 'alert-info');
    box.textContent = s.latest_msg || 'در حال انجام...';
    updateStepper(id, s.latest_step);
    if (track) track.disabled = true;

    if (s.latest_step === 'waiting_captcha' && s.captcha_orig && cap) {
      cap.hidden = false;
      const img = document.getElementById('img'+id);
      const src = '/captchas/' + encodeURIComponent(s.captcha_orig);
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
    } else if (s.latest_step !== 'submit' && cap) {
      cap.hidden = true;
    }
  }
}

let pollTimer = setInterval(poll, 1200);
document.addEventListener('visibilitychange', () => {
  if (document.hidden) { clearInterval(pollTimer); pollTimer = null; }
  else if (!pollTimer) { pollTimer = setInterval(poll, 1200); poll(); }
});
poll();
</script>{% endblock %}'''

DETAIL = r'''{% extends "base" %}{% block content %}
{% set expired = (p.paused_reason or '') == 'expired' %}
<div class="flex flex-between items-center mb-3 flex-wrap gap-2">
  <div class="flex items-center gap-2 flex-wrap">
    <a class="btn btn-sm btn-outline" href="/">→ بازگشت</a>
    <b class="num">{{p.tracking_number}}</b>
    {% if p.label %}<span class="badge badge-info">{{p.label}}</span>{% endif %}
    {% if expired %}
      <span class="badge badge-muted">⏱ منقضی</span>
    {% elif p.paused %}
      <span class="badge badge-warning">⏸ متوقف</span>
    {% else %}
      <span class="badge badge-success">فعال</span>
    {% endif %}
  </div>
  {% if expired %}
    <span class="badge badge-muted" style="padding:.6rem 1rem">منقضی — بیش از ۶ ماه</span>
  {% else %}
    <button id="track" class="btn btn-primary">🔄 رهگیری الآن</button>
  {% endif %}
</div>

{% if expired %}
<div class="card mb-3">
  <div class="expired-hero" style="margin-top:0">
    ⚠️ اطلاعات این مرسوله به دلیل گذشت بیش از شش ماه از سامانه پست قابل رهگیری نیست.
    برای رهگیری مجدد ابتدا وضعیت آن را از دیتابیس بازنشانی کنید.
  </div>
</div>
{% endif %}

<div class="row cols-8-4">
  <div>
    <div class="card">
      {% if expired %}
        <div id="logs" class="log" {% if not last_logs %}hidden{% endif %}>
          {% for l in last_logs %}<span class="line"><span class="ts">[{{l.timestamp[11:19]}}]</span> {{l.message}}</span>{% endfor %}
        </div>
      {% else %}
        <div id="banner" class="alert alert-info">آماده</div>
        <div class="stepper" id="stepper">
          <div class="dot" data-step="loading"></div>
          <div class="dot" data-step="waiting_captcha"></div>
          <div class="dot" data-step="submit"></div>
          <div class="dot" data-step="end"></div>
        </div>

        <div class="captcha-box" id="captcha" hidden>
          <div class="flex flex-between items-center">
            <h6 style="margin:0">کد امنیتی را وارد کنید</h6>
            <span class="timer" id="timer"></span>
          </div>
          <img id="captchaImg" alt="کد امنیتی" style="margin-top:8px">
          <div class="captcha-row">
            <input id="captchaCode" class="form-control" maxlength="4" inputmode="numeric" placeholder="----">
            <button id="captchaSubmit" class="btn btn-success">تأیید</button>
          </div>
        </div>

        <div id="logs" class="log mt-3" {% if not last_logs %}hidden{% endif %}>
          {% for l in last_logs %}<span class="line"><span class="ts">[{{l.timestamp[11:19]}}]</span> {{l.message}}</span>{% endfor %}
        </div>
      {% endif %}
    </div>

    <div class="card mt-3">
      <h6>📅 تاریخچه رویدادها <span class="muted">({{events|length}})</span></h6>
      {% for d in days %}
        <div class="day-group">
          <div class="day-head"><span>📆 {{ d.date }}</span><span class="muted">{{ d.events|length }} رویداد</span></div>
          {% for e in d.events %}
            <div class="day-event">
              <div class="ev-time">{{ e.time_str or '—' }}</div>
              <div class="ev-body">
                <b>{{ e.description }}</b>
                {% if e.location %}<span class="lbl">📍 {{ e.location }}</span>{% endif %}
              </div>
            </div>
          {% endfor %}
        </div>
      {% else %}<p class="muted">رویدادی ثبت نشده است.</p>{% endfor %}
    </div>
  </div>

  <div>
    <div class="card">
      <h6>ℹ️ اطلاعات مرسوله</h6>
      <div class="muted" style="line-height:2.1">
        آخرین بررسی: <b>{{p.last_checked or '—'}}</b><br>
        آخرین موفقیت: <b>{{p.last_success or '—'}}</b><br>
        وضعیت توقف: <b>{{p.paused_reason or 'خیر'}}</b>
      </div>
    </div>

    <div class="card mt-3">
      <h6>📊 تاریخچه بررسی‌ها</h6>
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
{% block scripts %}
{% if not expired %}
<script>
const PID = {{p.id}};
const banner = document.getElementById('banner');
const logs = document.getElementById('logs');
const cap = document.getElementById('captcha');
const capImg = document.getElementById('captchaImg');
const code = document.getElementById('captchaCode');
const track = document.getElementById('track');
const submitBtn = document.getElementById('captchaSubmit');
const stepper = document.getElementById('stepper');
const STEP_ORDER = ['loading','captcha','waiting_captcha','submit','loaded','end'];

let seen = 0, timer = null, capSrc = '', captchaEnd = 0;

function addLine(s) {
  logs.hidden = false;
  const d = document.createElement('span');
  d.className = 'line';
  const ts = document.createElement('span');
  ts.className = 'ts'; ts.textContent = `[${s.t||''}]`;
  d.append(ts, ' ' + (s.msg||''));
  logs.appendChild(d);
  logs.scrollTop = logs.scrollHeight;
  banner.textContent = s.msg || '';
  banner.className = 'alert alert-info';
  updateStepper(s.step);
}

function updateStepper(step) {
  const idx = STEP_ORDER.indexOf(step);
  stepper.querySelectorAll('.dot').forEach(d => {
    const i = STEP_ORDER.indexOf(d.dataset.step);
    d.classList.toggle('done', i < idx);
    d.classList.toggle('active', d.dataset.step === step);
  });
}

async function poll() {
  try {
    const d = await api('/api/status/' + PID);
    for (const s of (d.steps||[]).slice(seen)) addLine(s);
    seen = (d.steps||[]).length;

    if (d.steps?.length) {
      const last = d.steps[d.steps.length - 1];
      if (last.step === 'waiting_captcha' && last.data?.orig) {
        const src = '/captchas/' + encodeURIComponent(last.data.orig);
        if (src !== capSrc) { capImg.src = src; capSrc = src; code.value = ''; }
        cap.hidden = false;
        captchaEnd = new Date(last.data.expires).getTime();
        if (!timer) timer = setInterval(tickTimer, 500);
      } else if (last.step === 'submit') {
        cap.hidden = true;
        if (timer) { clearInterval(timer); timer = null; }
        banner.className = 'alert alert-success';
      } else {
        cap.hidden = true;
      }
      if (['error','expired','captcha_wrong','timeout'].includes(last.step)) {
        banner.className = 'alert alert-danger';
      }
    }

    if (d.done && !d.running) {
      if (timer) { clearInterval(timer); timer = null; }
      if (track) { track.disabled = false; track.textContent = '🔄 رهگیری الآن'; }
      cap.hidden = true;

      const stepKinds = new Set((d.steps || []).map(x => x.step));
      if (stepKinds.has('delivered')) {
        setTimeout(() => location.href = '/?delivered=' + PID, 1000);
      } else if (stepKinds.has('expired') || stepKinds.has('out_for_delivery')) {
        setTimeout(() => location.reload(), 1200);
      }
    }
  } catch {}
}

function tickTimer() {
  const left = Math.max(0, Math.floor((captchaEnd - Date.now()) / 1000));
  const tm = document.getElementById('timer');
  if (tm) tm.textContent = left ? left + ' ثانیه' : 'منقضی';
  if (!left && timer) { clearInterval(timer); timer = null; }
}

if (track) track.onclick = async () => {
  if (timer) { clearInterval(timer); timer = null; }
  logs.replaceChildren(); seen = 0; cap.hidden = true;
  banner.textContent = 'در حال شروع...';
  banner.className = 'alert alert-info';
  track.disabled = true;
  track.innerHTML = '<span class="spinner"></span> در حال اجرا';
  try {
    await api('/api/parcels/' + PID + '/track', {method:'POST'});
    const t = setInterval(poll, 700);
    setTimeout(() => clearInterval(t), 1000 * 60 * 20);
    poll();
  } catch (e) {
    toast(e.message, 'err');
    track.disabled = false; track.textContent = '🔄 رهگیری الآن';
  }
};

submitBtn.onclick = async () => {
  const v = code.value.trim();
  if (!/^\d{4}$/.test(v)) { toast('کد باید چهار رقم باشد', 'err'); return; }
  submitBtn.disabled = true;
  try {
    await api('/api/parcels/' + PID + '/captcha', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({code: v})
    });
    cap.hidden = true;
    banner.textContent = 'کد دریافت شد؛ در حال ارسال...';
    banner.className = 'alert alert-info';
    if (timer) { clearInterval(timer); timer = null; }
  } catch (e) { toast(e.message, 'err'); }
  finally { submitBtn.disabled = false; }
};

(async () => {
  const d = await api('/api/status/' + PID);
  if (d.running) {
    logs.replaceChildren(); logs.hidden = false;
    if (track) { track.disabled = true; track.innerHTML = '<span class="spinner"></span> در حال اجرا'; }
    const t = setInterval(poll, 700);
    setTimeout(() => clearInterval(t), 1000 * 60 * 20);
    poll();
  } else {
    seen = d.steps?.length || 0;
  }
})();
</script>
{% endif %}
{% endblock %}'''

LOGS = r'''{% extends "base" %}{% block content %}
<div class="flex flex-between items-center mb-3 flex-wrap gap-2">
  <h5 style="margin:0">📋 لاگ سیستم</h5>
  <div class="flex gap-2 flex-wrap">
    {% if current_step or current_q %}
      <a href="/logs" class="btn btn-sm btn-outline">✕ پاک کردن فیلترها</a>
    {% endif %}
    <a href="/" class="btn btn-sm btn-outline">→ بازگشت به داشبورد</a>
  </div>
</div>

<!-- ─── Stats ────────────────────────────────────────────────────── -->
<div class="grid" style="grid-template-columns:repeat(auto-fit,minmax(180px,1fr));margin-bottom:16px">
  <div class="card stat blue">
    <div class="stat-label">مجموع لاگ‌ها</div>
    <div class="stat-value">{{ total }}</div>
    <div class="stat-sub">در دیتابیس</div>
  </div>
  <div class="card stat red">
    <div class="stat-label">خطاها</div>
    <div class="stat-value">{{ errors }}</div>
    <div class="stat-sub">error · captcha_wrong · timeout · expired</div>
  </div>
  <div class="card stat green">
    <div class="stat-label">نمایش داده شده</div>
    <div class="stat-value">{{ logs|length }}</div>
    <div class="stat-sub">{% if current_step or current_q %}پس از فیلتر{% else %}آخرین رکوردها{% endif %}</div>
  </div>
  <div class="card stat gray">
    <div class="stat-label">حجم دیتابیس</div>
    <div class="stat-value">{{ db_size_str }}</div>
    <div class="stat-sub">WAL mode</div>
  </div>
</div>

<!-- ─── Step distribution ────────────────────────────────────────── -->
{% if step_counts %}
<div class="card mb-3" style="padding:14px">
  <div class="muted" style="font-size:.8rem;margin-bottom:8px">توزیع مراحل:</div>
  <div class="flex flex-wrap gap-2">
    {% for step, cnt in step_counts %}
      <a href="/logs?step={{ step }}"
         class="badge {{ step_classes.get(step, 'badge-muted') }}"
         style="text-decoration:none;{% if current_step == step %}outline:2px solid var(--post-ink){% endif %}">
        {{ step }} · {{ cnt }}
      </a>
    {% endfor %}
  </div>
</div>
{% endif %}

<!-- ─── Filters ──────────────────────────────────────────────────── -->
<div class="card mb-3" style="padding:14px">
  <form method="get" class="flex gap-2 flex-wrap items-center">
    <input class="form-control" name="q" value="{{ current_q }}"
           placeholder="جستجو در پیام، شماره مرسوله..."
           style="flex:1;min-width:200px">
    <select class="form-control" name="step" style="width:auto;min-width:140px">
      <option value="">همه مراحل</option>
      {% for step, cnt in step_counts %}
        <option value="{{ step }}" {% if step == current_step %}selected{% endif %}>
          {{ step }} ({{ cnt }})
        </option>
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

<!-- ─── Recent failures ──────────────────────────────────────────── -->
{% if failures %}
<div class="card mb-3" style="border-color:color-mix(in srgb,var(--post-red) 40%,var(--post-line))">
  <h6 style="color:var(--post-red)">⚠️ خطاهای اخیر <span class="muted">({{ failures|length }})</span></h6>
  {% for f in failures %}
    <div style="padding:10px 0;{% if not loop.last %}border-bottom:1px solid var(--post-line){% endif %}">
      <div class="flex flex-between flex-wrap gap-2 items-center">
        <div class="flex gap-2 items-center flex-wrap">
          <span class="badge {{ step_classes.get(f.step, 'badge-danger') }}">{{ f.step }}</span>
          {% if f.parcel_id %}
            <a href="/parcel/{{ f.parcel_id }}" class="num" style="font-size:.8rem">#{{ f.parcel_id }}</a>
            {% if f.tracking_number %}
              <span class="muted" style="font-family:var(--post-mono);font-size:.72rem">{{ f.tracking_number }}</span>
            {% endif %}
          {% endif %}
        </div>
        <span class="muted" style="font-size:.75rem">{{ f.timestamp[:19] }} · {{ f.age }}</span>
      </div>
      <div style="margin-top:6px;font-size:.85rem" dir="rtl">{{ f.message|render_log_msg }}</div>
    </div>
  {% endfor %}
</div>
{% endif %}

<!-- ─── Main log table ───────────────────────────────────────────── -->
<div class="card" style="padding:0;overflow:hidden">
  <div class="table-wrap">
    <table class="tb" dir="ltr">
      <thead><tr>
        <th>Time</th><th>Age</th><th>Parcel</th><th>Step</th><th>Message</th>
      </tr></thead>
      <tbody>
      {% for l in logs %}
        <tr>
          <td style="font-family:var(--post-mono);color:var(--post-muted);white-space:nowrap;font-size:.78rem">{{ l.timestamp[:19] }}</td>
          <td style="font-family:var(--post-mono);color:var(--post-muted);white-space:nowrap;font-size:.75rem">{{ l.age }}</td>
          <td>
            {% if l.parcel_id %}
              <a href="/parcel/{{ l.parcel_id }}" style="color:var(--post-blue);text-decoration:none;font-family:var(--post-mono);font-size:.8rem">#{{ l.parcel_id }}</a>
            {% else %}
              <span class="muted">—</span>
            {% endif %}
          </td>
          <td><span class="badge {{ step_classes.get(l.step, 'badge-muted') }}">{{ l.step }}</span></td>
          <td dir="rtl" style="font-size:.83rem">{{ l.message|render_log_msg }}</td>
        </tr>
      {% else %}
        <tr><td colspan="5" style="text-align:center;padding:40px" class="muted">
          {% if current_step or current_q %}هیچ نتیجه‌ای برای فیلتر فعلی پیدا نشد.{% else %}هنوز لاگی ثبت نشده است.{% endif %}
        </td></tr>
      {% endfor %}
      </tbody>
    </table>
  </div>
</div>

<!-- ─── Developer details ────────────────────────────────────────── -->
<div class="card mt-3">
  <h6>🛠 اطلاعات توسعه‌دهنده</h6>
  <div class="grid" style="grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:14px;font-size:.85rem">
    <div><span class="muted">نسخه:</span> <b>{{ version }}</b></div>
    <div><span class="muted">Python:</span> <b>{{ py_version }}</b></div>
    <div><span class="muted">مدت اجرا:</span> <b>{{ uptime }}</b></div>
    <div><span class="muted">زمان‌بند:</span> <b>{% if sched_running %}✅ فعال{% else %}❌ غیرفعال{% endif %}</b></div>
    <div><span class="muted">رهگیری‌های فعال:</span> <b>{{ active_runs }}</b></div>
    <div><span class="muted">منطقه زمانی:</span> <b>{{ tz_name }}</b></div>
    <div><span class="muted">حجم دیتابیس:</span> <b>{{ db_size_str }}</b></div>
    <div><span class="muted">مرسولات:</span> <b>{{ num_parcels }}</b></div>
    <div><span class="muted">رویدادها:</span> <b>{{ num_events }}</b></div>
    <div><span class="muted">اجراهای رهگیری:</span> <b>{{ num_runs }}</b></div>
    <div><span class="muted">لاگ‌ها:</span> <b>{{ num_logs }}</b></div>
  </div>

  <div class="muted mt-3" style="font-size:.76rem;line-height:1.9;padding-top:12px;border-top:1px solid var(--post-line)">
    <div><b>مسیر دیتابیس:</b> <code>{{ db_path }}</code></div>
    <div><b>مسیر لاگ دیباگ:</b> <code>{{ debug_dir }}</code> · دسترسی از طریق <code>/debug/&lt;filename.html&gt;</code> (آخرین ۲۰ فایل نگه داشته می‌شود)</div>
    <div><b>زمان‌بندی:</b> هر ساعت (cron minute=0) · <b>CAPTCHA timeout:</b> {{ captcha_timeout }}s · <b>REQUEST_TIMEOUT:</b> 12s connect / 25s read</div>
    <div><b>رفتار:</b> تحویل → توقف + ذخیره عکس · منقضی → توقف دستی · کپچای اشتباه → توقف + امکان تلاش مجدد</div>
    <div style="margin-top:6px;opacity:.8">ساخته‌شده با ❤️ در Termux · Flask + SQLite + APScheduler</div>
  </div>
</div>
{% endblock %}'''

NOTFOUND = r'''{% extends "base" %}{% block content %}
<div class="card empty" style="max-width:520px;margin:40px auto">
  <div class="icon">🔍</div>
  <h5>صفحه پیدا نشد</h5>
  <p class="muted">این صفحه وجود ندارد یا دیگر در دسترس نیست.</p>
  <div class="flex gap-2 flex-wrap" style="justify-content:center">
    <button class="btn btn-outline" onclick="history.length>1?history.back():location.href='/'">→ بازگشت به صفحه قبل</button>
    <a class="btn btn-primary" href="/">🏠 بازگشت به صفحه اصلی</a>
  </div>
</div>{% endblock %}'''

# Register templates with Jinja's DictLoader so no templates/ directory is needed.
TEMPLATES = {"base": BASE, "index": INDEX, "detail": DETAIL, "logs": LOGS, "notfound": NOTFOUND}
app.jinja_env.loader = DictLoader(TEMPLATES)


# ── Jinja filter: linkify [debug/xxx.html] markers in log messages ─────────

@app.template_filter("render_log_msg")
def render_log_msg(msg):
    """Escape a log message and turn [debug/<file>.html] into a clickable link."""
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

@app.errorhandler(404)
def not_found(e):
    """JSON for /api/*, an HTML page for everything else."""
    if request.path.startswith("/api/"):
        return jsonify(ok=False, error="پیدا نشد."), 404
    return render_template("notfound", title="صفحه پیدا نشد"), 404


# ═══════════════════════════════════════════════════════════════════════════
# WEB ROUTES
# ═══════════════════════════════════════════════════════════════════════════

@app.get("/")
def index():
    """Dashboard page."""
    with db() as c:
        rows = c.execute("""
            SELECT p.*,
                (SELECT date_str FROM events e WHERE e.parcel_id=p.id
                 ORDER BY CAST(e.seq AS INTEGER) DESC, e.id DESC LIMIT 1) last_date,
                (SELECT description FROM events e WHERE e.parcel_id=p.id
                 ORDER BY CAST(e.seq AS INTEGER) DESC, e.id DESC LIMIT 1) last_desc
            FROM parcels p ORDER BY p.id DESC""").fetchall()

    now = datetime.now(IRAN_TZ)
    parcels = []
    for r in rows:
        d = dict(r)
        d["delivered_expired"] = is_delivery_expired(r, now)
        parcels.append(d)
    return render_template("index", parcels=parcels)


@app.get("/parcel/<int:pid>")
def parcel_detail(pid):
    """Detail page for an undelivered parcel."""
    with db() as c:
        parcel = c.execute("SELECT * FROM parcels WHERE id=?", (pid,)).fetchone()
        if not parcel or is_delivered_row(parcel):
            abort(404)  # delivered parcels have no detail page
        events = c.execute(
            "SELECT * FROM events WHERE parcel_id=? ORDER BY CAST(seq AS INTEGER) DESC, id DESC",
            (pid,)).fetchall()
        runs = c.execute(
            "SELECT * FROM runs WHERE parcel_id=? ORDER BY id DESC LIMIT 30", (pid,)).fetchall()
        logs = c.execute(
            "SELECT * FROM logs WHERE parcel_id=? ORDER BY id DESC LIMIT 50", (pid,)).fetchall()
    return render_template("detail", p=parcel, events=events, days=group_by_day(events),
                           runs=runs, last_logs=list(reversed(logs)))


@app.post("/parcel/<int:pid>/delete")
def delete_from_page(pid):
    """Form-handler for the delete button on the detail page."""
    with STATE_LOCK:
        if pid in ACTIVE:
            abort(409, "ابتدا صبر کنید تا رهگیری تمام شود.")
    with db() as c:
        delete_parcel_cascade(c, pid)
    return redirect(url_for("index"))


# ── Logs page (rich: filters, stats, dev info) ─────────────────────────────

# Maps a log `step` to a CSS badge class.
STEP_BADGE_CLASSES = {
    "start":            "badge-info",
    "loading":          "badge-info",
    "captcha":          "badge-cyan",
    "waiting_captcha":  "badge-warning",
    "submit":           "badge-info",
    "loaded":           "badge-success",
    "delivered":        "badge-delivered",
    "out_for_delivery": "badge-purple",
    "expired":          "badge-muted",
    "end":              "badge-info",
    "error":            "badge-danger",
    "timeout":          "badge-danger",
    "captcha_wrong":    "badge-danger",
}


@app.get("/logs")
def logs_page():
    """Filterable log viewer with statistics."""
    step_filter = (request.args.get("step") or "").strip()[:50]
    q_filter = (request.args.get("q") or "").strip()[:100]
    try:
        limit = int(request.args.get("limit", 500))
    except (TypeError, ValueError):
        limit = 500
    limit = max(20, min(limit, 2000))

    where: list[str] = []
    params: list[Any] = []
    if step_filter:
        where.append("l.step = ?")
        params.append(step_filter)
    if q_filter:
        where.append("(l.message LIKE ? OR CAST(l.parcel_id AS TEXT) = ? OR p.tracking_number LIKE ?)")
        params.extend([f"%{q_filter}%", q_filter, f"%{q_filter}%"])

    where_sql = (" WHERE " + " AND ".join(where)) if where else ""

    with db() as c:
        rows = c.execute(
            "SELECT l.*, p.tracking_number, p.label "
            "FROM logs l LEFT JOIN parcels p ON p.id = l.parcel_id"
            + where_sql +
            " ORDER BY l.id DESC LIMIT ?",
            params + [limit],
        ).fetchall()

        total = c.execute("SELECT COUNT(*) FROM logs").fetchone()[0]
        errors = c.execute(
            "SELECT COUNT(*) FROM logs WHERE step IN ('error','captcha_wrong','timeout','expired')"
        ).fetchone()[0]
        step_counts = [
            (r["step"], r["n"])
            for r in c.execute(
                "SELECT step, COUNT(*) AS n FROM logs GROUP BY step ORDER BY n DESC"
            ).fetchall()
        ]
        failures = c.execute(
            "SELECT l.*, p.tracking_number "
            "FROM logs l LEFT JOIN parcels p ON p.id = l.parcel_id "
            "WHERE l.step IN ('error','captcha_wrong','timeout','expired') "
            "ORDER BY l.id DESC LIMIT 10"
        ).fetchall()
        num_parcels = c.execute("SELECT COUNT(*) FROM parcels").fetchone()[0]
        num_events = c.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        num_runs = c.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        num_logs = total

    now = datetime.now(IRAN_TZ)
    logs_view = [{**dict(r), "age": _age_str(r["timestamp"], now)} for r in rows]
    failures_view = [{**dict(r), "age": _age_str(r["timestamp"], now)} for r in failures]

    try:
        db_size = DB_PATH.stat().st_size if DB_PATH.exists() else 0
    except OSError:
        db_size = 0

    try:
        sched_running = bool(scheduler.running)
    except Exception:
        sched_running = False

    with STATE_LOCK:
        active_runs = len(ACTIVE)

    return render_template(
        "logs",
        logs=logs_view,
        failures=failures_view,
        step_counts=step_counts,
        step_classes=STEP_BADGE_CLASSES,
        total=total,
        errors=errors,
        current_step=step_filter,
        current_q=q_filter,
        limit=limit,
        db_size_str=_fmt_bytes(db_size),
        db_path=str(DB_PATH),
        debug_dir=str(DEBUG_DIR),
        version=APP_VERSION,
        py_version=sys.version.split()[0],
        uptime=_fmt_duration((now - APP_START_TIME).total_seconds()),
        sched_running=sched_running,
        active_runs=active_runs,
        num_parcels=num_parcels,
        num_events=num_events,
        num_runs=num_runs,
        num_logs=num_logs,
        captcha_timeout=CAPTCHA_TIMEOUT,
        tz_name="IRST (UTC+03:30)",
    )


@app.get("/captchas/<path:name>")
def captcha_file(name):
    """Serve temporary CAPTCHA PNGs (never cached)."""
    return send_from_directory(str(CAPTCHA_DIR), name, max_age=0)


@app.get("/couriers/<path:name>")
def courier_file(name):
    """Serve downloaded courier photos (cache for 1 day)."""
    return send_from_directory(str(COURIER_DIR), name, max_age=86400)


@app.get("/debug/<name>")
def debug_file(name):
    """Serve HTML debug dumps, rejecting any path traversal attempt."""
    if not name.endswith(".html") or "/" in name or "\\" in name or ".." in name:
        abort(404)
    return send_from_directory(str(DEBUG_DIR), name, max_age=0)


# ═══════════════════════════════════════════════════════════════════════════
# API
# ═══════════════════════════════════════════════════════════════════════════

@app.get("/api/parcels")
def api_list():
    """List all parcels, newest first."""
    with db() as c:
        rows = c.execute("SELECT * FROM parcels ORDER BY id DESC").fetchall()
    return jsonify([dict(x) for x in rows])


@app.post("/api/parcels")
def api_add():
    """Register a parcel and start tracking it."""
    data = request.get_json(silent=True) or request.form.to_dict()
    number = str(data.get("tracking_number", "")).strip()
    label = str(data.get("label", "")).strip()[:200]
    if not re.fullmatch(r"\d{13,24}", number):
        return jsonify(ok=False, error="شماره مرسوله باید ۱۳ تا ۲۴ رقم باشد."), 400
    try:
        with db() as c:
            cur = c.execute(
                "INSERT INTO parcels(tracking_number,label,created_at) VALUES(?,?,?)",
                (number, label or None, now_iso()),
            )
            pid = cur.lastrowid
    except __import__("sqlite3").IntegrityError:
        return jsonify(ok=False, error="این مرسوله قبلاً ثبت شده است."), 409
    start_tracking(pid, number)
    return jsonify(ok=True, parcel_id=pid, tracking_number=number)


@app.get("/api/parcels/<int:pid>")
def api_get(pid):
    """Get a parcel's record, events, and up to 30 recent runs."""
    with db() as c:
        p = c.execute("SELECT * FROM parcels WHERE id=?", (pid,)).fetchone()
        if not p:
            return jsonify(ok=False, error="مرسوله پیدا نشد."), 404
        events = c.execute(
            "SELECT * FROM events WHERE parcel_id=? ORDER BY CAST(seq AS INTEGER) DESC, id DESC",
            (pid,)).fetchall()
        runs = c.execute(
            "SELECT * FROM runs WHERE parcel_id=? ORDER BY id DESC LIMIT 30", (pid,)).fetchall()
    return jsonify(parcel=dict(p), events=[dict(x) for x in events],
                   runs=[dict(x) for x in runs])


@app.get("/api/parcels/<int:pid>/delivery")
def api_delivery(pid):
    """Day-grouped delivery history and courier metadata (409 if not delivered)."""
    with db() as c:
        p = c.execute("SELECT * FROM parcels WHERE id=?", (pid,)).fetchone()
        if not p:
            return jsonify(ok=False, error="مرسوله پیدا نشد."), 404
        if not is_delivered_row(p):
            return jsonify(ok=False, error="این مرسوله هنوز تحویل داده نشده است."), 409
        events = c.execute(
            "SELECT * FROM events WHERE parcel_id=? ORDER BY CAST(seq AS INTEGER) DESC, id DESC",
            (pid,)).fetchall()
    return jsonify(
        ok=True, tracking_number=p["tracking_number"], label=p["label"],
        courier_name=p["courier_name"], courier_img=p["courier_img"],
        delivered_at=p["delivered_at"], days=group_by_day(events),
    )


@app.delete("/api/parcels/<int:pid>")
def api_delete(pid):
    """Delete a parcel and cascade-delete its events/runs/logs."""
    with STATE_LOCK:
        if pid in ACTIVE:
            return jsonify(ok=False, error="این مرسوله در حال رهگیری است؛ بعداً دوباره تلاش کنید."), 409
    with db() as c:
        if not delete_parcel_cascade(c, pid):
            return jsonify(ok=False, error="مرسوله پیدا نشد."), 404
    with STATE_LOCK:
        RUNS.pop(pid, None)
    return jsonify(ok=True)


@app.post("/api/parcels/<int:pid>/track")
def api_track(pid):
    """Start a manual tracking run."""
    with db() as c:
        p = c.execute(
            "SELECT id,tracking_number,paused_reason,delivered FROM parcels WHERE id=?", (pid,)
        ).fetchone()
        if not p:
            return jsonify(ok=False, error="مرسوله پیدا نشد."), 404
        if p["delivered"] or (p["paused_reason"] or "") == DELIVERED_REASON:
            return jsonify(
                ok=False,
                error="این مرسوله قبلاً تحویل گیرنده شده و نیازی به رهگیری مجدد نیست.",
            ), 409
        if (p["paused_reason"] or "") == EXPIRED_REASON:
            return jsonify(
                ok=False,
                error="اطلاعات این مرسوله منقضی شده (بیش از ۶ ماه) و قابل رهگیری نیست.",
            ), 409
        c.execute("UPDATE parcels SET paused=0,paused_reason=NULL WHERE id=?", (pid,))
    with STATE_LOCK:
        if pid in ACTIVE:
            return jsonify(ok=False, error="این مرسوله در حال حاضر در حال رهگیری است."), 409
    start_tracking(pid, p["tracking_number"])
    return jsonify(ok=True, message="رهگیری آغاز شد.")


@app.post("/api/parcels/<int:pid>/captcha")
def api_captcha(pid):
    """Accept the 4-digit code for a waiting run."""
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
def api_status(pid):
    """Live step-by-step status of one parcel's run."""
    return jsonify(get_state(pid))


@app.get("/api/active_status")
def api_active_status():
    """Summarize all runs held in memory."""
    with STATE_LOCK:
        snapshot = {pid: st for pid, st in RUNS.items()}
    result = {}
    for pid, st in snapshot.items():
        steps = st.steps
        latest = steps[-1] if steps else {"step": "", "msg": "", "data": {}}
        captcha_expires = None
        if latest.get("step") == "waiting_captcha":
            captcha_expires = (latest.get("data") or {}).get("expires")

        # Derive terminal reason by scanning the WHOLE step list,
        # not just the last one (which is always "end").
        terminal = _terminal_reason(steps) if st.done else None

        result[str(pid)] = {
            "running": st.running,
            "done": st.done,
            "terminal": terminal,
            "latest_step": latest.get("step", ""),
            "latest_msg": latest.get("msg", ""),
            "captcha_orig": (latest.get("data") or {}).get("orig")
                            if latest.get("step") == "waiting_captcha" else None,
            "captcha_expires": captcha_expires,
        }
    return jsonify(result)


# ═══════════════════════════════════════════════════════════════════════════
# STARTUP
# ═══════════════════════════════════════════════════════════════════════════

def bootstrap():
    """Initialize the database, clean temp files and start the scheduler."""
    init_db()

    # Clean up leftover unsolved captcha images from previous runs (solved/ is kept).
    for f in CAPTCHA_DIR.glob("captcha_*.png"):
        f.unlink(missing_ok=True)

    if not scheduler.running:
        scheduler.add_job(
            hourly_job, CronTrigger(minute=0, timezone=IRAN_TZ),
            id="hourly_tracking", max_instances=1, coalesce=True,
            misfire_grace_time=300, replace_existing=True,
        )
        scheduler.start()
        atexit.register(lambda: scheduler.shutdown(wait=False) if scheduler.running else None)

    print("=" * 62)
    print(f"  Post Tracker v{APP_VERSION} : http://{HOST}:{PORT}")
    print(f"  Database           : {DB_PATH}")
    print(f"  Debug HTML dumps   : {DEBUG_DIR}")
    print(f"  Captchas (temp)    : {CAPTCHA_DIR}")
    print(f"  Captchas (solved)  : {SOLVED_DIR}")
    print(f"  CAPTCHA timeout    : {CAPTCHA_TIMEOUT}s")
    print(f"  Delivered handling : auto-pause + courier photo + popup")
    print(f"  Delivered >6mo tag : shown on dashboard")
    print(f"  Out-for-delivery   : courier card on dashboard (non-pausing)")
    print(f"  Mode               : manual CAPTCHA (OCR disabled)")
    print("=" * 62)


if __name__ == "__main__":
    bootstrap()
    app.run(host=HOST, port=PORT, debug=False, threaded=True, use_reloader=False)
