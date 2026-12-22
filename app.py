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
import atexit, hashlib, json, os, re, secrets, sqlite3, threading, time, traceback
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
from jinja2 import DictLoader
from markupsafe import Markup, escape
from werkzeug.security import check_password_hash, generate_password_hash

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
TZ = timezone(timedelta(hours=3, minutes=30), "IRST")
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
         "timeout": "d", "captcha_wrong": "d"}

app = Flask(__name__)
app.config.update(
    JSON_AS_ASCII=False,
    SECRET_KEY=ENV("SECRET_KEY") or secrets.token_hex(32),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
)
app.jinja_env.autoescape = True
app.jinja_env.globals["RC"] = {"owner": "w", "admin": "v"}

ts = lambda: datetime.now(TZ).isoformat(timespec="seconds")
sha = lambda s: hashlib.sha256(s.encode()).hexdigest()


# ─────────────────────────── database ───────────────────────────
@contextmanager
def db():
    c = sqlite3.connect(str(DB_PATH), timeout=30)
    c.row_factory = sqlite3.Row
    try:
        for p in ("busy_timeout=30000", "foreign_keys=ON", "synchronous=NORMAL", "temp_store=MEMORY"):
            c.execute("PRAGMA " + p)
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def Q(sql, *a, one=False):
    with db() as c:
        cur = c.execute(sql, a)
        return cur.fetchone() if one else cur.fetchall()


def X(sql, *a):
    with db() as c:
        return c.execute(sql, a).lastrowid


def init_db():
    with db() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY AUTOINCREMENT,username TEXT UNIQUE NOT NULL,full_name TEXT NOT NULL,
          contact TEXT NOT NULL,password_hash TEXT NOT NULL,api_key_hash TEXT UNIQUE,role TEXT NOT NULL DEFAULT 'user',
          active INTEGER NOT NULL DEFAULT 1,created_at TEXT NOT NULL,last_login TEXT,api_key_created_at TEXT);
        CREATE TABLE IF NOT EXISTS parcels(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,tracking_number TEXT NOT NULL,
          label TEXT,created_at TEXT NOT NULL,last_checked TEXT,last_success TEXT,last_error TEXT,paused INTEGER NOT NULL DEFAULT 0,
          paused_reason TEXT,delivered INTEGER NOT NULL DEFAULT 0,delivered_at TEXT,courier_name TEXT,courier_img TEXT,
          UNIQUE(user_id,tracking_number),FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE);
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT,parcel_id INTEGER NOT NULL,date_str TEXT,time_str TEXT,
          seq TEXT,description TEXT,location TEXT,first_seen TEXT NOT NULL,UNIQUE(parcel_id,date_str,time_str,description),
          FOREIGN KEY(parcel_id) REFERENCES parcels(id) ON DELETE CASCADE);
        CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY AUTOINCREMENT,parcel_id INTEGER NOT NULL,started_at TEXT NOT NULL,
          finished_at TEXT,success INTEGER NOT NULL DEFAULT 0,error TEXT,new_events INTEGER NOT NULL DEFAULT 0,
          FOREIGN KEY(parcel_id) REFERENCES parcels(id) ON DELETE CASCADE);
        CREATE TABLE IF NOT EXISTS logs(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER,parcel_id INTEGER,timestamp TEXT NOT NULL,
          step TEXT NOT NULL,message TEXT NOT NULL,FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE SET NULL);
        CREATE INDEX IF NOT EXISTS i_ev ON events(parcel_id);
        CREATE INDEX IF NOT EXISTS i_run ON runs(parcel_id,id DESC);
        CREATE INDEX IF NOT EXISTS i_lu ON logs(user_id,id DESC);
        CREATE INDEX IF NOT EXISTS i_lp ON logs(parcel_id,id DESC);
        CREATE INDEX IF NOT EXISTS i_par ON parcels(user_id,id DESC);""")
        for t in ("parcels", "logs"):
            if "user_id" not in {r[1] for r in c.execute(f"PRAGMA table_info({t})")}:
                c.execute(f"ALTER TABLE {t} ADD COLUMN user_id INTEGER")


# ─────────────────────────── auth ───────────────────────────
def current_user():
    if "_user" not in g:
        r = session.get("uid") and Q("SELECT id,username,full_name,contact,role,active FROM users WHERE id=?",
                                     session["uid"], one=True)
        g._user = dict(r) if r and r["active"] else None
    return g._user


def api_user():
    a = request.headers.get("Authorization", "")
    if a.lower().startswith("bearer "):
        r = Q("SELECT id,username,full_name,contact,role,active FROM users WHERE api_key_hash=?",
              sha(a[7:].strip()), one=True)
        return dict(r) if r and r["active"] else None
    return current_user()


def guard(admin=False, api=False):
    def deco(fn):
        @wraps(fn)
        def w(*a, **k):
            u = api_user() if api else current_user()
            if not u:
                return (jsonify(ok=False, error="احراز هویت لازم است."), 401) if api \
                    else redirect(url_for("login", next=request.path))
            if admin and u["role"] not in ADMINS:
                abort(403)
            g.u = u
            return fn(*a, **k)
        return w
    return deco


def own(p, u):
    return bool(p) and (u["role"] in ADMINS or p["user_id"] == u["id"])


def get_parcel(pid, api=False):
    p = Q("SELECT * FROM parcels WHERE id=?", pid, one=True)
    if not own(p, g.u):
        abort(404)
    return p


is_done = lambda p: bool(p["delivered"]) or p["paused_reason"] == DELIVERED
is_exp = lambda p: p["paused_reason"] == EXPIRED


# ─────────────────────────── runtime state ───────────────────────────
@dataclass
class RunState:
    steps: list = field(default_factory=list)
    running: bool = True
    done: bool = False
    terminal: str = None


LOCK = threading.RLock()
RUNS: dict[int, RunState] = {}
ACTIVE: set[int] = set()
CAP_EV: dict[int, threading.Event] = {}
CAP_CODE: dict[int, str] = {}
OWNER: dict[int, int] = {}


def emit(pid, step, msg, data=None):
    with LOCK:
        RUNS.setdefault(pid, RunState()).steps.append(
            {"step": step, "msg": str(msg), "data": data, "t": datetime.now(TZ).strftime("%H:%M:%S")})
        uid = OWNER.get(pid)
    try:
        X("INSERT INTO logs(user_id,parcel_id,timestamp,step,message) VALUES(?,?,?,?,?)",
          uid, pid, ts(), step, str(msg)[:1000])
    except Exception:
        app.logger.exception("log failed")


def get_state(pid):
    with LOCK:
        s = RUNS.get(pid)
        if not s:
            return {"running": False, "done": True, "steps": [], "terminal": None}
        return {"running": s.running, "done": s.done, "steps": list(s.steps), "terminal": s.terminal}


def terminal(steps):
    k = {s["step"] for s in steps}
    return next((x for x in ("delivered", "expired", "error", "timeout", "captcha_wrong") if x in k), None)


def cleanup(pid, delay=60):
    def f():
        time.sleep(delay)
        with LOCK:
            if pid not in ACTIVE:
                for d in (RUNS, CAP_EV, CAP_CODE, OWNER):
                    d.pop(pid, None)
    threading.Thread(target=f, daemon=True).start()


# ─────────────────────────── html parsing ───────────────────────────
txt = lambda el: re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()


def has_results(s):
    return bool(s.select_one("#listView .event-item, #trackingResults .event-item"))


def parse_results(html):
    soup = BeautifulSoup(html, "html.parser") if isinstance(html, str) else html
    root = soup.find(id="listView") or soup.find(id="trackingResults")
    items = root.select(".event-item") if root else []
    evs = []
    for i, item in enumerate(items):
        title = item.select_one(".event-title")
        if not title:
            continue
        man = title.select_one(".show-postman")
        name = man.get("data-fullname") if man else None
        for b in title.find_all(["button", "a"]):
            b.decompose()
        when, where = "", ""
        for sp in item.select(".event-meta span"):
            if sp.select_one(".fa-clock"):
                when = txt(sp)
            elif sp.select_one(".fa-location-dot"):
                where = txt(sp)
        date, _, clock = when.rpartition(" - ")
        evs.append({"date": date or when, "time": clock if date else "",
                    "seq": str(len(items) - i), "description": txt(title),
                    "location": where, "courier_name": name})
    return {"events": evs}


def build_form(soup, number, code):
    data = {el["name"]: el.get("value", "") for el in soup.select("#searchForm input[name]")}
    data.update(ParcelCode=number, Captcha=code)
    return data


def server_error(soup):
    for sel in (".alert-danger", ".text-danger", ".field-validation-error",
                ".validation-summary-errors", "#lblError", "#lblMessage",
                "#resultsHost .alert", "#resultsHost .text-danger"):
        for n in soup.select(sel):
            if 3 < len(t := txt(n)) < 500:
                return t
    host = soup.find(id="resultsHost")
    if host:
        for t in re.findall(r"[\u0600-\u06FF][^<>]{6,300}", host.get_text(" ", strip=True)):
            if any(k in t for k in ("کد", "اشتباه", "نامعتبر", "خطا", "مجدد", "امنیتی")):
                return t.strip()
    return None


# ─────────────────────────── captcha solving ───────────────────────────
def solve_captcha_svg(svg_bytes):
    """Extract the 4 digits from Iran Post's SVG captcha.
    Returns a 4-digit string or '' if the layout is unexpected.
    Falls back silently — caller handles '' by showing the image to a human.
    """
    try:
        txt_ = svg_bytes.decode("utf-8", errors="replace")
        soup = BeautifulSoup(txt_, "html.parser")
        digits = []
        for t in soup.find_all("text"):
            par = t.parent
            skip = False
            while par is not None and getattr(par, "name", None):
                if par.name in ("defs", "clipPath", "mask", "symbol"):
                    skip = True
                    break
                par = par.parent
            if skip:
                continue
            s = (t.get_text() or "").strip()
            if not s:
                continue
            for ch in s:
                if ch.isdigit():
                    digits.append(ch)
        if len(digits) == 4:
            return "".join(digits)
        return ""
    except Exception:
        return ""


def _submit_captcha_code(s, url, form_soup, number, code, pid):
    """POST the solved code; return (success, response_soup_or_None)."""
    try:
        post = s.post(SEARCH_URL, data=build_form(form_soup, number, code), timeout=TIMEOUT,
                      headers={"Referer": url, "Origin": SITE})
        post.raise_for_status()
    except requests.RequestException as e:
        emit(pid, "error", f"خطا در ارسال اطلاعات به سرور پست: {e}")
        return False, None
    return True, BeautifulSoup(post.text, "html.parser")


# ─────────────────────────── misc helpers ───────────────────────────
def dump_html(number, label, html):
    name = f"{label}_{number[-6:]}_{int(time.time())}.html"
    try:
        (DEBUG_DIR / name).write_text(html, encoding="utf-8")
        for o in sorted(DEBUG_DIR.glob("*.html"), key=lambda p: p.stat().st_mtime)[:-DEBUG_KEEP]:
            o.unlink(missing_ok=True)
    except OSError:
        pass
    return name


def prune_solved():
    cut = time.time() - SOLVED_DAYS * 86400
    for f in SOLVED_DIR.glob("*"):
        try:
            f.stat().st_mtime < cut and f.unlink(missing_ok=True)
        except OSError:
            pass


def fetch(s, url, **k):
    r = s.get(url, timeout=TIMEOUT, **k)
    r.raise_for_status()
    return r


def settle(path, code):
    try:
        if code and path.exists():
            path.replace(SOLVED_DIR / f"{path.stem}_{code}{path.suffix}")
        else:
            path.unlink(missing_ok=True)
    except OSError:
        pass


def finalize(pid, html_or_soup):
    evs = parse_results(html_or_soup)["events"]
    dl, cn = False, None
    if evs:
        d = evs[0]["description"]
        dl, ofd = match(d, DONE_PAT), match(d, OUT_PAT)
        if dl or ofd:
            cn = evs[0]["courier_name"]
            who = f" — نامه‌رسان: {cn}" if cn else ""
            emit(pid, "delivered" if dl else "out_for_delivery",
                 ("مرسوله تحویل گیرنده شده است" if dl else "مرسوله در دست نامه‌رسان است") + who)
    return {"events": evs, "delivered": dl, "courier_name": cn}


# ─────────────────────────── tracking ───────────────────────────
def track_parcel(pid, number):
    s = requests.Session()
    s.headers.update(HEADERS)
    url = TRACK_URL.format(number)
    emit(pid, "loading", "در حال بارگذاری صفحه رهگیری...")
    try:
        r = fetch(s, url)
    except requests.RequestException as e:
        return emit(pid, "error", f"خطا در دریافت صفحه رهگیری: {e}")
    soup = BeautifulSoup(r.text, "html.parser")
    if has_results(soup):
        emit(pid, "loaded", "نتایج مستقیماً از صفحه دریافت شد")
        return finalize(pid, r.text)
    emit(pid, "captcha", "در حال دریافت تصویر کد امنیتی...")
    pic, form = soup.find(id="captchaImage"), soup.find(id="searchForm")
    if not pic or not pic.get("src") or not form:
        return emit(pid, "error",
                    f"فرم یا تصویر کپچا در صفحه پیدا نشد. [debug/{dump_html(number, 'page', r.text)}]")
    cap_url = urljoin(r.url, pic["src"])
    cap_headers = {
        "Referer": r.url,
        "Accept": "image/avif,image/webp,image/png,image/svg+xml,image/*,*/*;q=0.8",
        "X-Requested-With": "XMLHttpRequest",
        "Sec-Fetch-Dest": "image",
        "Sec-Fetch-Mode": "no-cors",
        "Sec-Fetch-Site": "same-origin",
    }
    try:
        cr = fetch(s, cap_url, headers=cap_headers)
    except requests.RequestException as e:
        return emit(pid, "error", f"خطا در دریافت تصویر کپچا: {e}  [url={cap_url[:120]}]")

    # ---- detect real type ----
    ctype = (cr.headers.get("Content-Type") or "").lower()
    body = cr.content
    head = body[:8]
    stripped = body.lstrip()
    is_png = head.startswith(b"\x89PNG\r\n\x1a\n")
    is_jpg = head.startswith(b"\xff\xd8\xff")
    is_gif = head.startswith((b"GIF87a", b"GIF89a"))
    is_svg = (b"<svg" in body[:200].lower()) or ("svg" in ctype) or stripped.startswith(b"<?xml")
    is_img = is_png or is_jpg or is_gif or is_svg or ctype.startswith("image/")
    if len(body) < 50 or not is_img:
        ts_tag = int(time.time() * 1000)
        bad_name = f"captcha_bad_{number[-6:]}_{ts_tag}.bin"
        try:
            (DEBUG_DIR / bad_name).write_bytes(body[:200_000])
        except OSError:
            pass
        preview = ""
        try:
            preview = re.sub(r"\s+", " ", body.decode("utf-8", errors="replace")[:400]).strip()
        except Exception:
            preview = repr(head)
        persian_err = ""
        for kw in ("کد", "امنیتی", "منقضی", "غیرمجاز", "خطا", "دسترسی", "کپچا", "تکرار", "زیاد"):
            if kw in preview:
                persian_err = preview[:300]
                break
        msg = (f"پاسخ سرور برای تصویر کپچا معتبر نیست "
               f"[status={cr.status_code} ctype={ctype or '-'} len={len(body)} first={head!r}]")
        if persian_err:
            msg += f" — سرور: {persian_err}"
        msg += f" [debug/{bad_name}]"
        return emit(pid, "error", msg)

    if is_svg:
        ext = ".svg"
    elif is_png:
        ext = ".png"
    elif is_jpg:
        ext = ".jpg"
    elif is_gif:
        ext = ".gif"
    else:
        ext = ".png"

    fn = f"captcha_{pid}_{int(time.time() * 1000)}{ext}"
    path = CAPTCHA_DIR / fn
    try:
        path.write_bytes(cr.content)
    except OSError as e:
        return emit(pid, "error", f"خطا در ذخیره تصویر کپچا: {e}")
    solved, ev = None, threading.Event()
    try:
        # ---- AUTO-SOLVE (opt-in via AUTO_CAPTCHA, default on) ----
        if AUTO_CAPTCHA and ext == ".svg":
            auto_code = solve_captcha_svg(cr.content)
            if auto_code:
                emit(pid, "submit", f"کد امنیتی به‌صورت خودکار خوانده شد ({auto_code})؛ در حال ارسال...")
                ok_post, rs = _submit_captcha_code(s, url, soup, number, auto_code, pid)
                if ok_post and rs is not None:
                    if has_results(rs):
                        solved = auto_code
                        emit(pid, "loaded", "رهگیری با موفقیت انجام شد (کپچا خودکار).")
                        return finalize(pid, rs)
                    page_txt = (rs.find(id="resultsHost") or rs).get_text(" ", strip=True)
                    if "شش ماه" in page_txt or re.search(r"\b1002\b", page_txt):
                        return emit(pid, "expired", "اطلاعات این مرسوله به دلیل گذشت بیش از شش ماه در دسترس نیست.")
                    err_txt = server_error(rs)
                    emit(pid, "captcha",
                         f"کد خودکار پذیرفته نشد ({err_txt or 'نتیجه‌ای دریافت نشد'}؛ تلاش مجدد دستی)...")

        # ---- MANUAL FALLBACK ----
        with LOCK:
            CAP_EV[pid] = ev
            CAP_CODE.pop(pid, None)
        emit(pid, "waiting_captcha", "لطفاً کد امنیتی تصویر را وارد کنید.",
             {"orig": fn, "timeout": CAPTCHA_TIMEOUT,
              "expires": (datetime.now(TZ) + timedelta(seconds=CAPTCHA_TIMEOUT)).isoformat()})
        ok = ev.wait(CAPTCHA_TIMEOUT)
        with LOCK:
            code = CAP_CODE.pop(pid, None)
            CAP_EV.pop(pid, None)
        if not ok or not code:
            return emit(pid, "timeout",
                        "مهلت وارد کردن کد امنیتی به پایان رسید." if not ok else "کد امنیتی دریافت نشد.")
        emit(pid, "submit", "کد امنیتی دریافت شد؛ در حال ارسال به سرور پست...")
        ok_post, rs = _submit_captcha_code(s, url, soup, number, code, pid)
        if not ok_post or rs is None:
            return
        if has_results(rs):
            solved = code
            emit(pid, "loaded", "رهگیری با موفقیت انجام شد.")
            return finalize(pid, rs)
        page = (rs.find(id="resultsHost") or rs).get_text(" ", strip=True)
        if "شش ماه" in page or re.search(r"\b1002\b", page):
            return emit(pid, "expired", "اطلاعات این مرسوله به دلیل گذشت بیش از شش ماه در دسترس نیست.")
        err = server_error(rs)
        emit(pid, "captcha_wrong",
             (f"خطای سرور: {err}" if err else "نتیجه‌ای دریافت نشد (کد اشتباه یا تغییر ساختار صفحه).")
             + f" [debug/{dump_html(number, 'no_result', str(rs))}]")
    finally:
        settle(path, solved)


def save_events(pid, evs):
    n, st = 0, ts()
    key = lambda d, t, x, l: (norm(d), t or "", norm(x), norm(l or ""))
    with db() as c:
        old = {key(r["date_str"], r["time_str"], r["description"], r["location"]): r["id"]
               for r in c.execute("SELECT * FROM events WHERE parcel_id=?", (pid,))}
        for e in evs:
            k = key(e["date"], e["time"], e["description"], e["location"])
            if k in old:
                c.execute("UPDATE events SET seq=?,location=? WHERE id=?",
                          (e["seq"], e["location"], old[k]))
            else:
                old[k] = c.execute(
                    "INSERT INTO events(parcel_id,date_str,time_str,seq,description,location,first_seen) VALUES(?,?,?,?,?,?,?)",
                    (pid, e["date"], e["time"], e["seq"], e["description"], e["location"], st)).lastrowid
                n += 1
    return n


def fail_reason(steps):
    """Return the *message* of the first failing step (not the generic 'end')."""
    for s in steps:
        if s.get("step") in ("expired", "timeout", "captcha_wrong", "error"):
            return s.get("msg") or s["step"]
    return "tracking failed"


def run_tracking(pid, number):
    started, ok, err, n = ts(), 0, None, 0
    try:
        emit(pid, "start", "فرآیند رهگیری آغاز شد.")
        res = track_parcel(pid, number)
        fin = ts()
        if res:
            n, ok, d = save_events(pid, res["events"]), 1, res["delivered"]
            X("UPDATE parcels SET last_checked=?,last_success=?,last_error=NULL,paused=?,paused_reason=?,delivered=?,"
              "delivered_at=COALESCE(?,delivered_at),courier_name=? WHERE id=?",
              fin, fin, int(d), DELIVERED if d else None, int(d),
              fin if d else None, res["courier_name"], pid)
        else:
            err = fail_reason(get_state(pid)["steps"])
            X("UPDATE parcels SET last_checked=?,last_error=?,paused=1,paused_reason=? WHERE id=?",
              fin, err[:500], err[:500], pid)
        X("INSERT INTO runs(parcel_id,started_at,finished_at,success,error,new_events) VALUES(?,?,?,?,?,?)",
          pid, started, fin, ok, err, n)
        emit(pid, "end",
             (f"پایان رهگیری — {n} رویداد جدید" +
              ("؛ مرسوله تحویل شده است." if res["delivered"] else " ثبت شد.")) if ok
             else f"رهگیری ناموفق — {err}")
    except Exception as e:
        app.logger.error("Tracking error %s: %s\n%s", pid, e, traceback.format_exc())
        err = str(e)[:300]
        emit(pid, "error", f"خطای داخلی: {err}")
        try:
            X("UPDATE parcels SET last_checked=?,last_error=?,paused=1,paused_reason=? WHERE id=?",
              ts(), err, "worker exception", pid)
            X("INSERT INTO runs(parcel_id,started_at,finished_at,success,error,new_events) VALUES(?,?,?,0,?,0)",
              pid, started, ts(), err)
        except Exception:
            app.logger.exception("save failed run")
    finally:
        with LOCK:
            ACTIVE.discard(pid)
            if st := RUNS.get(pid):
                st.running, st.done = False, True
                st.terminal = terminal(st.steps)
            CAP_CODE.pop(pid, None)
            if ev := CAP_EV.pop(pid, None):
                ev.set()
        cleanup(pid)


def start_tracking(pid, number, uid):
    with LOCK:
        if pid in ACTIVE:
            return False
        old = RUNS.get(pid)
        if old and not old.running:
            RUNS.pop(pid, None)
        ACTIVE.add(pid)
        RUNS[pid], OWNER[pid] = RunState(), uid
        RUNS[pid].steps.append({"step": "start", "msg": "در انتظار شروع...", "data": None,
                                "t": datetime.now(TZ).strftime("%H:%M:%S")})
    threading.Thread(target=run_tracking, args=(pid, number), daemon=True, name=f"parcel-{pid}").start()
    return True


# ─────────────────────────── scheduler ───────────────────────────
scheduler = BackgroundScheduler(timezone=TZ, daemon=True)


def hourly_job():
    prune_solved()
    for r in Q("SELECT id,tracking_number,user_id FROM parcels "
               "WHERE paused=0 AND COALESCE(paused_reason,'') NOT IN (?,?) AND user_id IS NOT NULL",
               EXPIRED, DELIVERED):
        start_tracking(r["id"], r["tracking_number"], r["user_id"])


# ═══════════════════════════════════════════════════════════════════════
#  Templates — inlined for single-file deployability (matches repo layout)
# ═══════════════════════════════════════════════════════════════════════
CSS = r'''
:root{color-scheme:light dark;--navy:light-dark(#08317d,#0d1a33);--navy2:light-dark(#0b3f9c,#132347);--blue:light-dark(#0077cc,#2b8ce0);
--blue2:light-dark(#00aaff,#4fa6f5);--hd:light-dark(#08317d,#4fa6f5);--yel:#ffc107;--red:#dc3545;--grn:#198754;--bg:light-dark(#f0f3f8,#0a1120);
--bg2:light-dark(#e6ecf5,#101a2e);--card:light-dark(#fff,#141f36);--ink:light-dark(#0f1f3a,#e6edf7);--mut:light-dark(#5b6b85,#8fa1bd);
--line:light-dark(#dde5f0,#1f2d47);--sh:0 1px 3px #0002,0 6px 20px #0001;--mono:"JetBrains Mono","SF Mono",Menlo,monospace}
html[data-theme=light]{color-scheme:light}html[data-theme=dark]{color-scheme:dark}
*{box-sizing:border-box}[hidden]{display:none!important}
body{margin:0;min-height:100vh;color:var(--ink);font:15px/1.6 Vazirmatn,system-ui,Tahoma,sans-serif;-webkit-font-smoothing:antialiased;
background:radial-gradient(1100px 560px at 100% -10%,color-mix(in srgb,var(--blue) 10%,transparent),transparent 60%),
radial-gradient(900px 500px at -10% 110%,color-mix(in srgb,var(--yel) 8%,transparent),transparent 60%) fixed,var(--bg)}
h5,h6{margin:0 0 14px;color:var(--hd)}h5{font-size:1.05rem}h6{font-size:.95rem}
.wrap{max-width:1280px;margin-inline:auto;padding:0 16px}main.wrap{padding-block:24px 40px}
.ltr{direction:ltr;text-align:left;font-family:var(--mono)}.mut,small{color:var(--mut);font-size:.82rem}small{display:block;margin-top:4px}
.fb{display:flex;justify-content:space-between;align-items:center;gap:8px}.fl{display:flex;gap:8px;align-items:center;flex-wrap:wrap}.fw{flex-wrap:wrap}
.mt{margin-top:16px}.mt2{margin-top:8px}.mb{margin-bottom:16px}.w100{width:100%}.c{text-align:center}
.nav{position:sticky;top:0;z-index:100;background:linear-gradient(135deg,var(--navy),var(--navy2));box-shadow:0 2px 12px #0003;padding:10px 0;color:#fff}
.nav .wrap{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.brand{color:#fff;font-weight:800;text-decoration:none;display:flex;align-items:center;gap:10px}.brand small{color:#fffb;margin:0;font-weight:400;font-size:.7rem}
.logo,.av{background:var(--yel);color:#08317d;display:grid;place-items:center;font-weight:800}.logo{width:38px;height:38px;border-radius:10px;font-size:1.2rem}
.av{width:28px;height:28px;border-radius:50%;font-size:.85rem}
.um{position:relative}.um summary{list-style:none;cursor:pointer;display:flex;align-items:center;gap:8px;padding:6px 10px;border-radius:10px;background:#ffffff1f}
.um summary::-webkit-details-marker{display:none}
.role{font-size:.65rem;padding:.15rem .45rem;border-radius:5px;background:#fff3}.role.owner{background:#f59e0b;color:#1f2937}.role.admin{background:#7c3aed}
.dd{position:absolute;top:100%;inset-inline-start:0;margin-top:6px;min-width:200px;background:var(--card);border:1px solid var(--line);border-radius:10px;box-shadow:var(--sh);padding:6px;z-index:200}
.dd a,.dd button{display:block;width:100%;text-align:start;padding:8px 12px;color:var(--ink);text-decoration:none;border-radius:6px;background:none;border:0;font:inherit;font-size:.88rem;cursor:pointer}
.dd a:hover,.dd button:hover{background:var(--bg2)}.dd hr{border:0;border-top:1px solid var(--line);margin:4px 0}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;border-radius:8px;font:inherit;font-weight:600;font-size:.92rem;padding:9px 16px;
border:1px solid transparent;cursor:pointer;text-decoration:none;white-space:nowrap;transition:transform .08s,filter .15s}
.btn:active{transform:scale(.97)}.btn:disabled{opacity:.55;cursor:not-allowed}.btn:hover:not(:disabled){filter:brightness(1.08)}
.btn.sm{padding:6px 12px;font-size:.82rem}.btn.p{background:linear-gradient(135deg,var(--blue),var(--blue2));color:#fff}
.btn.s{background:var(--grn);color:#fff}.btn.w{background:linear-gradient(135deg,var(--yel),#e0a800);color:#08317d}
.btn.o{background:none;color:var(--mut);border-color:var(--line)}.btn.o:hover:not(:disabled){color:var(--ink);border-color:var(--mut)}
.btn.d{background:none;color:var(--red);border-color:color-mix(in srgb,var(--red) 40%,transparent)}
.btn.l{background:none;color:#fff;border-color:#fff6}.btn.t{background:#ffffff1f;color:#fff;border-color:#fff3;width:38px;height:38px;padding:0;font-size:1.05rem}
label{display:block;font-size:.85rem;color:var(--mut);font-weight:600}
.fc{display:block;width:100%;margin-top:6px;padding:11px 14px;border-radius:8px;border:1px solid var(--line);background:var(--bg2);color:var(--ink);font:inherit;font-size:.95rem}
.fc:focus,.btn:focus-visible,summary:focus-visible{outline:none;border-color:var(--blue);box-shadow:0 0 0 4px color-mix(in srgb,var(--blue) 22%,transparent)}
.fm{display:grid;gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;box-shadow:var(--sh);padding:20px}
.bd{display:inline-flex;align-items:center;gap:4px;padding:.28rem .6rem;border-radius:6px;font-weight:700;font-size:.74rem;line-height:1;background:var(--c,var(--mut));color:#fff}
.bd.i{--c:var(--blue)}.bd.s{--c:var(--grn)}.bd.w{--c:var(--yel);color:#08317d}.bd.d{--c:var(--red)}.bd.m{--c:var(--mut)}.bd.v{--c:#7c3aed}.bd.c{--c:#0891b2}
.bd.k{background:linear-gradient(135deg,#16a34a,#22c55e)}
.alert,.hero,.cap{--c:var(--blue);background:color-mix(in srgb,var(--c) 9%,var(--card));border:1px solid color-mix(in srgb,var(--c) 32%,var(--line));border-radius:8px;padding:12px 14px;font-size:.88rem}
.alert.warn,.cap{--c:var(--yel)}.alert.ok,.hero.ok{--c:var(--grn)}.alert.bad{--c:var(--red)}.alert.mut{--c:var(--mut)}
.row{display:grid;gap:16px}@media(min-width:992px){.r48{grid-template-columns:1fr 2fr;align-items:start}.r84{grid-template-columns:2fr 1fr;align-items:start}.stick{position:sticky;top:84px}}
.grid{display:grid;gap:16px;grid-template-columns:repeat(auto-fill,minmax(min(340px,100%),1fr))}.grid.st{grid-template-columns:repeat(auto-fit,minmax(170px,1fr))}
.num{font-family:var(--mono);font-weight:700;direction:ltr;color:var(--hd);overflow-wrap:anywhere}
.hero{display:flex;gap:14px;align-items:center;margin-top:12px}.hero.click{cursor:pointer;transition:border-color .15s}.hero.click:hover{border-color:var(--c)}
.ph{width:64px;height:64px;border-radius:50%;object-fit:cover;border:3px solid var(--c);background:var(--bg2);flex-shrink:0;display:grid;place-items:center;font-size:1.6rem}
.hero .ttl{font-weight:800;color:var(--c);font-size:.9rem}.hero .nm{font-weight:700}.hero .ds{font-weight:600;font-size:.88rem}
.cap{border-style:dashed;margin-top:12px}.cap img{max-height:64px;border-radius:6px;border:1px solid var(--line);background:#fff;margin-top:8px;display:block}
.cr{display:flex;gap:8px;margin-top:10px;align-items:center;flex-wrap:wrap}.cr .fc{margin:0;max-width:150px;text-align:center;letter-spacing:.4em;font:800 1.1rem var(--mono)}
.tm{font:800 .82rem var(--mono);color:var(--red)}
.sp{display:flex;gap:6px;margin-top:12px}.sp i{flex:1;height:5px;border-radius:3px;background:var(--line);transition:background .3s}
.sp i.done{background:var(--grn)}.sp i.on{background:linear-gradient(90deg,var(--blue),var(--blue2));animation:pulse 1.4s ease infinite}
@keyframes pulse{50%{opacity:.5}}@keyframes spin{to{transform:rotate(360deg)}}
.spin{width:14px;height:14px;border:2px solid #fff5;border-top-color:#fff;border-radius:50%;animation:spin .8s linear infinite}
.log{background:#0a1424;color:#cfe0ff;border-radius:8px;padding:14px;max-height:320px;overflow:auto;direction:ltr;text-align:left;font:12px/1.7 var(--mono)}
.log .line{display:block;padding:3px 0;border-bottom:1px dashed #ffffff0d}.log b{color:#60a5fa;font-weight:400;margin-inline-end:4px}
.day{margin-bottom:18px}.day-head{display:flex;justify-content:space-between;padding:8px 12px;border-radius:8px;color:#fff;font-weight:700;font-size:.9rem;background:linear-gradient(135deg,var(--navy),var(--navy2))}
.day-head span+span{font-weight:400;opacity:.75}.ev{display:flex;gap:12px;padding:10px 12px;border-bottom:1px solid var(--line)}.ev:last-child{border-bottom:0}
.ev-t{font:700 .85rem var(--mono);color:var(--blue);direction:ltr;min-width:48px}.ev div{min-width:0}
.toasts{position:fixed;bottom:20px;inset-inline-start:20px;display:flex;flex-direction:column;gap:10px;z-index:9999}
.toast{background:#0f1f3a;color:#fff;padding:12px 18px;border-radius:12px;box-shadow:0 12px 40px #0004;max-width:340px;font-size:.9rem;transition:.4s}
.toast.ok{background:var(--grn)}.toast.err{background:var(--red)}
.empty{text-align:center;padding:48px 24px}.empty .i{font-size:3rem;opacity:.6}
.tw{overflow:auto}table{width:100%;border-collapse:collapse;font-size:.84rem}
th{background:var(--bg2);text-align:start;padding:12px;font-weight:700;border-bottom:1px solid var(--line)}td{padding:10px 12px;border-bottom:1px solid var(--line);vertical-align:top}
tr:hover td{background:color-mix(in srgb,var(--blue) 4%,transparent)}code{background:var(--bg2);padding:2px 6px;border-radius:4px;font-family:var(--mono);font-size:.78rem}
a.dbg{color:#fbbf24;font:.78rem var(--mono);text-decoration:none;border-bottom:1px dashed #fbbf24}
.stat b{display:block;font-size:1.7rem;font-weight:800;line-height:1.1}.stat.b b{color:var(--blue)}.stat.r b{color:var(--red)}.stat.g b{color:var(--grn)}.stat.m b{color:var(--mut);font-size:1.15rem}
.foot{margin-top:40px;padding:24px 0;border-top:1px solid var(--line);text-align:center;color:var(--mut);font-size:.8rem}
.modal{position:fixed;inset:0;z-index:1000;display:grid;place-items:center;padding:16px;background:#050c1c99;backdrop-filter:blur(4px)}
.mc{position:relative;width:100%;max-width:520px;max-height:88vh;overflow:auto;background:var(--card);border:1px solid var(--line);border-radius:12px;box-shadow:var(--sh);padding:22px}
.x{position:absolute;top:10px;inset-inline-start:10px;border:0;background:var(--bg2);color:var(--ink);width:32px;height:32px;border-radius:8px;cursor:pointer}
.auth{max-width:420px;margin:48px auto}.auth h2{margin:0 0 18px;text-align:center;color:var(--hd)}.auth .alt{text-align:center;margin-top:16px;color:var(--mut);font-size:.85rem}
.auth a{color:var(--blue);text-decoration:none}.us{font-size:.75rem;min-height:1.2em;margin-top:4px}.us.ok{color:var(--grn)}.us.no{color:var(--red)}
hr{border:0;border-top:1px solid var(--line);margin:18px 0}
pre.code{background:#0a1424;color:#cfe0ff;border-radius:8px;padding:12px;overflow:auto;direction:ltr;text-align:left;font:12px/1.6 var(--mono);margin:6px 0;white-space:pre-wrap;word-break:break-all}
@media(max-width:640px){.card{padding:16px}.ph{width:52px;height:52px}}
@media(prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
'''

LIB = r'''
const $=s=>document.querySelector(s),$$=s=>[...document.querySelectorAll(s)];
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>'#'+c.charCodeAt(0)+';');
const R=document.documentElement,K='post-tracker-theme';
$('#theme').onclick=()=>{const d=R.dataset.theme=='dark'||(R.dataset.theme=='auto'&&matchMedia('(prefers-color-scheme:dark)').matches);R.dataset.theme=localStorage[K]=d?'light':'dark'};
addEventListener('click',e=>{const d=$('.um');d&&!d.contains(e.target)&&d.removeAttribute('open')});
function toast(m,k=''){const t=document.createElement('div');t.className='toast '+k;t.textContent=m;$('#toasts').append(t);setTimeout(()=>t.style.opacity=0,3800);setTimeout(()=>t.remove(),4200)}
async function api(u,o={}){const r=await fetch(u,{credentials:'same-origin',...o});let j={};try{j=await r.json()}catch{}if(!r.ok)throw Error(j.error||'HTTP '+r.status);return j}
const post=(u,b)=>api(u,b?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)}:{method:'POST'});
const ORD=['loading','captcha','waiting_captcha','submit','loaded','end'],T={};
function stepper(id,st){const el=$('#sp'+id);if(!el)return;el.hidden=0;const i=ORD.indexOf(st);el.querySelectorAll('i').forEach(d=>{const k=ORD.indexOf(d.dataset.s);d.classList.toggle('done',k<i||(k==i&&st=='end'));d.classList.toggle('on',k==i&&st!='end')})}
function hideCap(id){const c=$('#cap'+id);if(c)c.hidden=1;clearInterval(T[id]);delete T[id]}
function showCap(id,orig,exp){const c=$('#cap'+id);if(!c)return;const im=$('#img'+id);if(!im)return;
const src='/captchas/'+encodeURIComponent(orig)+'?t='+Date.now();
if(im.dataset.orig!==orig){im.dataset.orig=orig;im.src=src;const ci=$('#code'+id);if(ci)ci.value=''}
c.hidden=0;
if(!T[id]&&exp){const end=+new Date(exp);const tm=$('#tm'+id);const tick=()=>{const l=Math.max(0,(end-Date.now())/1000|0);if(tm)tm.textContent=l?l+' ثانیه':'منقضی';if(!l)hideCap(id)};T[id]=setInterval(tick,500);tick()}}
async function sendCode(id,b){const v=($('#code'+id)?.value||'').trim();if(!/^\d{4}$/.test(v))return toast('کد باید چهار رقم باشد','err');b.disabled=1;
try{await post(`/api/parcels/${id}/captcha`,{code:v});hideCap(id);toast('کد ارسال شد','ok')}catch(e){toast(e.message,'err')}b.disabled=0}
const busy=b=>{if(!b)return;b.disabled=1;b.innerHTML='<span class="spin"></span> در حال اجرا'};
const idle=(b,txt)=>{if(!b)return;b.disabled=0;b.textContent=txt};
'''

BASE = r'''<!doctype html><html lang="fa" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>{{title or 'رهگیری مرسولات پستی'}}</title>
<script>document.documentElement.dataset.theme=localStorage['post-tracker-theme']||'auto'</script>
<link href="https://cdn.jsdelivr.net/gh/rastikerdar/vazirmatn@v33.003/Vazirmatn-font-face.css" rel="stylesheet"><style>''' + CSS + r'''</style></head><body>
<nav class="nav"><div class="wrap"><a class="brand" href="/"><span class="logo">📮</span><span>رهگیری مرسولات پستی<small>سامانه شخصی</small></span></a>
<div class="fl">{% if user %}{% if user.role in ('owner','admin') %}<a class="btn sm l" href="/admin">⚙️ پنل مدیریت</a>{% endif %}
<details class="um"><summary><span class="av">{{user.full_name[:1]|upper}}</span><span>{{user.full_name}}</span><span class="role {{user.role}}">{{user.role}}</span></summary>
<div class="dd"><a href="/account">👤 حساب کاربری</a><a href="/docs">📘 مستندات API</a><hr><form method="post" action="/logout"><button>🚪 خروج</button></form></div></details>
{% else %}<a class="btn sm l" href="/login">ورود</a><a class="btn sm p" href="/register">ثبت‌نام</a>{% endif %}
<button class="btn t" id="theme" aria-label="تغییر حالت نمایش">🌓</button></div></div></nav>
<main class="wrap">{% block content %}{% endblock %}</main>
<footer class="foot">سامانه شخصی رهگیری مرسولات — v{{v}} — ساخته‌شده با ❤️ در Termux</footer><div class="toasts" id="toasts"></div>
<script>''' + LIB + r'''</script>{% block scripts %}{% endblock %}</body></html>'''

MACROS = r'''{% macro cap(i) %}<div class="cap" id="cap{{i}}" hidden><div class="fb"><b>کد امنیتی را وارد کنید</b><span class="tm" id="tm{{i}}"></span></div>
<img id="img{{i}}" alt="کد امنیتی" width="112" height="48"><div class="cr"><input id="code{{i}}" class="fc" inputmode="numeric" maxlength="4" placeholder="----"><button class="btn s" onclick="sendCode({{i}},this)">تأیید</button></div></div>{% endmacro %}
{% macro sp(i) %}<div class="sp" id="sp{{i}}" hidden><i data-s="loading"></i><i data-s="waiting_captcha"></i><i data-s="submit"></i><i data-s="end"></i></div>{% endmacro %}
{% macro badges(p, dl, ex) %}{% if p.label %}<span class="bd i">{{p.label}}</span>{% endif %}
{% if dl %}<span class="bd k">✓ تحویل شد</span>{% if p.delivered_expired %}<span class="bd m">⏱ منقضی (بیش از ۶ ماه)</span>{% endif %}
{% elif ex %}<span class="bd m">⏱ منقضی</span>{% elif p.paused %}<span class="bd w" title="{{p.paused_reason}}">⏸ متوقف</span>{% else %}<span class="bd s">فعال</span>{% endif %}{% endmacro %}
{% macro field(label, name, val='', cls='', type='text', extra='') %}<label>{{label}}<input class="fc {{cls}}" name="{{name}}" type="{{type}}" value="{{val}}" {{extra|safe}}></label>{% endmacro %}
{% macro days_list(days) %}{% for d in days %}<div class="day"><div class="day-head"><span>📆 {{d.date}}</span><span>{{d.events|length}} رویداد</span></div>
{% for e in d.events %}<div class="ev"><b class="ev-t">{{e.time_str or '—'}}</b><div><b>{{e.description}}</b>{% if e.location %}<small>📍 {{e.location}}</small>{% endif %}</div></div>{% endfor %}</div>
{% else %}<p class="mut">رویدادی ثبت نشده است.</p>{% endfor %}{% endmacro %}'''

LOGIN = r'''{% extends "base" %}{% block content %}{% from "m" import field %}
<form method="post" class="card auth fm"><h2>🔐 ورود</h2>{% if error %}<div class="alert bad">{{error}}</div>{% endif %}
{{field('نام کاربری','username','','ltr','text','required autofocus autocomplete=username')}}
{{field('رمز عبور','password','','','password','required autocomplete=current-password')}}
<button class="btn p w100">ورود به حساب</button><div class="alt">حساب ندارید؟ <a href="/register">ثبت‌نام کنید</a></div></form>{% endblock %}'''

REGISTER = r'''{% extends "base" %}{% block content %}{% from "m" import field %}
<form method="post" class="card auth fm" id="reg"><h2>📝 ثبت‌نام</h2>{% if error %}<div class="alert bad">{{error}}</div>{% endif %}
<div>{{field('نام کاربری (انگلیسی، ۳ تا ۳۲ کاراکتر)','username','','ltr','text','id=uname required minlength=3 maxlength=32 pattern=[A-Za-z0-9_]+ autocomplete=username')}}<div class="us" id="us"></div></div>
{{field('نام و نام خانوادگی','full_name','','','text','required maxlength=100')}}
<div>{{field('ایمیل یا شماره تلفن','contact','','ltr','text','required maxlength=120')}}<small>فقط برای تماس؛ در ورود استفاده نمی‌شود.</small></div>
{{field('رمز عبور (حداقل ۸ کاراکتر)','password','','','password','required minlength=8 autocomplete=new-password')}}
{{field('تکرار رمز عبور','password2','','','password','required minlength=8 autocomplete=new-password')}}
<button class="btn p w100" id="rb">ساخت حساب</button><div class="alt">حساب دارید؟ <a href="/login">وارد شوید</a></div></form>{% endblock %}
{% block scripts %}<script>
let tm;const us=$('#us');
$('#uname').oninput=e=>{const v=e.target.value.trim();clearTimeout(tm);if(v.length<3){us.textContent='';return}
us.textContent='در حال بررسی...';us.className='us';
tm=setTimeout(async()=>{try{const r=await api('/api/username-available?u='+encodeURIComponent(v));
us.textContent=r.available?'✓ این نام کاربری آزاد است':'✗ این نام کاربری قبلاً گرفته شده';us.className='us '+(r.available?'ok':'no')}catch{us.textContent=''}},350)};
$('#reg').onsubmit=e=>{const f=e.target;if(f.password.value!=f.password2.value){e.preventDefault();return toast('رمزها یکسان نیستند','err')}$('#rb').disabled=1};
</script>{% endblock %}'''

INDEX = r'''{% extends "base" %}{% block content %}{% from "m" import cap, sp, badges %}
<div class="row r48">
<form class="card fm stick" id="add"><h5>➕ افزودن مرسوله جدید</h5>
<label>شماره مرسوله (۱۳ تا ۲۴ رقم)<input class="fc ltr" name="tracking_number" pattern="[0-9]{13,24}" required inputmode="numeric" placeholder="12345678901234567890"></label>
<label>برچسب اختیاری<input class="fc" name="label" maxlength="200" placeholder="مثلاً: سفارش کتاب"></label>
<button class="btn p w100">📮 افزودن و رهگیری</button></form>
<div><h5>📦 مرسولات شما <span class="mut">({{parcels|length}})</span></h5>
{% if parcels %}<div class="grid">{% for p in parcels %}{% include "card" %}{% endfor %}</div>
{% else %}<div class="card empty"><div class="i">📭</div><p class="mut">هنوز مرسوله‌ای اضافه نشده است. شماره مرسوله را در فرم کنار وارد کنید.</p></div>{% endif %}</div></div>
<div class="modal" id="dlv" hidden><div class="mc" role="dialog" aria-modal="true"><button class="x" id="dx" aria-label="بستن">✕</button><div id="db"></div></div></div>{% endblock %}
{% block scripts %}<script>
const M=$('#dlv');let rc=0;const closeM=()=>{M.hidden=1;rc&&location.reload()};
$('#dx').onclick=closeM;M.onclick=e=>e.target==M&&closeM();addEventListener('keydown',e=>e.key=='Escape'&&!M.hidden&&closeM());
const days=ds=>ds.map(d=>`<div class="day"><div class="day-head"><span>📆 ${esc(d.date)}</span><span>${d.events.length} رویداد</span></div>${d.events.map(e=>`<div class="ev"><b class="ev-t">${esc(e.time_str||'—')}</b><div><b>${esc(e.description)}</b>${e.location?`<small>📍 ${esc(e.location)}</small>`:''}</div></div>`).join('')}</div>`).join('')||'<p class="mut">رویدادی ثبت نشده است.</p>';
async function openP(id,fresh){try{const d=await api(`/api/parcels/${id}/delivery`);rc=fresh;
$('#db').innerHTML=`<div class="hero ${d.delivered?'ok':''}" style="margin:0">${d.courier_img?`<img class="ph" src="/couriers/${encodeURIComponent(d.courier_img)}" alt="">`:`<div class="ph">${d.delivered?'👤':'📦'}</div>`}<div><div class="ttl">${d.delivered?'✓ مرسوله تحویل گیرنده شده است':'📦 وضعیت مرسوله'}</div>${d.courier_name?`<div class="nm">نامه‌رسان: ${esc(d.courier_name)}</div>`:''}${d.delivered?`<small>تحویل در ${esc((d.delivered_at||'—').slice(0,16).replace('T',' '))}</small>`:''}</div></div><h6 class="mt">📅 تاریخچه رویدادها</h6>${days(d.days)}`;M.hidden=0}
catch(e){toast(e.message,'err');fresh&&location.reload()}}
$$('.hero.click').forEach(e=>e.onclick=()=>openP(e.dataset.id));
$('#add').onsubmit=async e=>{e.preventDefault();try{const j=await api('/api/parcels',{method:'POST',body:new URLSearchParams(new FormData(e.target))});toast('مرسوله اضافه شد، در حال رهگیری...','ok');location.href='/parcel/'+j.parcel_id}catch(x){toast(x.message,'err')}};
$$('.del').forEach(b=>b.onclick=async()=>{if(!confirm('این مرسوله حذف شود؟'))return;try{await api('/api/parcels/'+b.dataset.id,{method:'DELETE'});toast('حذف شد','ok');location.reload()}catch(e){toast(e.message,'err')}});
const HANDLED=new Set();
const REVEALED=new Set();
function onTrackClick(id){
  const b=$(`.track[data-id="${id}"]`); if(!b) return;
  b.disabled=true; b.innerHTML='<span class="spin"></span> در حال اجرا';
  const box=$('#st'+id); if(box){box.hidden=0;box.className='alert mt';box.textContent='در حال شروع رهگیری...'}
  post(`/api/parcels/${id}/track`).then(async ()=>{
    HANDLED.delete(id); REVEALED.delete(id);
    await refreshCard(id);
    poll();
  }).catch(e=>{
    toast(e.message,'err');
    b.disabled=false; b.textContent='رهگیری';
    if(box){box.hidden=0;box.className='alert mt bad';box.textContent=e.message}
  });
}
$$('.track').forEach(b=>b.onclick=()=>onTrackClick(b.dataset.id));

// Rebind click handlers inside a freshly-swapped card.
function bindCard(root){
  root.querySelectorAll('.track').forEach(b=>b.onclick=()=>onTrackClick(b.dataset.id));
  root.querySelectorAll('.del').forEach(b=>b.onclick=async()=>{if(!confirm('این مرسوله حذف شود؟'))return;try{await api('/api/parcels/'+b.dataset.id,{method:'DELETE'});toast('حذف شد','ok');location.reload()}catch(e){toast(e.message,'err')}});
  root.querySelectorAll('.hero.click').forEach(e=>e.onclick=()=>openP(e.dataset.id));
}
// Fetch the server-rendered card and swap it into the DOM in place.
async function refreshCard(id){
  try{
    const r=await api('/api/parcels/'+id+'/card');
    if(!r || !r.html) return;
    const tmp=document.createElement('div'); tmp.innerHTML=r.html.trim();
    const fresh=tmp.firstElementChild;
    const old=document.getElementById('p'+id);
    if(old && fresh){
      old.replaceWith(fresh);
      bindCard(fresh);
    }
  }catch(e){/* keep old card on error */}
}
async function poll(){
  let all;try{all=await api('/api/active_status')}catch{return}
  for(const [id,s] of Object.entries(all)){
    const box=$('#st'+id), cap=$('#cap'+id), b=$(`.track[data-id="${id}"]`);
    if(!box) continue;
    if(s.captcha_orig && s.latest_step==='waiting_captcha'){
      showCap(id,s.captcha_orig,s.captcha_expires);
      REVEALED.add(id);
    } else if(s.latest_step && s.latest_step!=='submit' && s.latest_step!=='waiting_captcha'){
      hideCap(id);
    }
    if(!s.done){
      const isErr = ['error','captcha_wrong','timeout','expired'].includes(s.latest_step);
      box.hidden=0;
      box.className='alert mt'+(s.latest_step==='waiting_captcha'?' warn':'')+(isErr?' bad':'');
      box.textContent=s.latest_msg||'در حال انجام...';
      stepper(id,s.latest_step);
      if(b){b.disabled=true; b.innerHTML='<span class="spin"></span> در حال اجرا'}
      continue;
    }
    if(HANDLED.has(id)) continue;
    HANDLED.add(id);
    hideCap(id);
    if(b){b.disabled=false; b.textContent='🔄 رهگیری مجدد'}
    if(s.terminal==='delivered'||s.terminal==='out_for_delivery'){
      toast(s.terminal_msg||s.latest_msg||'رهگیری موفق بود','ok');
      await refreshCard(id);
      await openP(id,true);
    } else if(s.terminal){
      const reason = (s.terminal_msg || s.last_error || s.latest_msg || 'رهگیری ناموفق بود.');
      box.hidden=0; box.className='alert mt bad';
      box.innerHTML = '<b>⚠️ رهگیری ناموفق</b><br>' + esc(reason)
        + (s.last_error && s.last_error !== reason ? '<br><small class="mut">' + esc(s.last_error) + '</small>' : '');
      await refreshCard(id);
    } else {
      toast('رهگیری انجام شد','ok');
      await refreshCard(id);
    }
  }
}
let pt=setInterval(poll,1000);
document.onvisibilitychange=()=>document.hidden?(clearInterval(pt),pt=0):pt||(pt=setInterval(poll,1000),poll());
poll();
</script>{% endblock %}'''

DETAIL = r'''{% extends "base" %}{% block content %}{% from "m" import cap, sp, badges, days_list %}
{% set ex = p.paused_reason == 'expired' %}{% set dl = p.delivered or p.paused_reason == 'delivered' %}{% set live = not ex and not dl %}
<div class="fb fw mb"><div class="fl"><a class="btn sm o" href="/">→ بازگشت</a><b class="num">{{p.tracking_number}}</b>{{badges(p,dl,ex)}}</div>
{% if not dl and not ex %}<button id="track" class="btn p">🔄 رهگیری الآن</button>{% endif %}</div>
{% if ex %}<div class="alert warn mb">⚠️ اطلاعات این مرسوله به دلیل گذشت بیش از شش ماه از سامانه پست قابل رهگیری نیست.</div>{% endif %}
<div class="row r84"><div>
{% if live or last_logs %}<div class="card">{% if live %}<div id="banner" class="alert">آماده</div>{{sp(p.id)}}{{cap(p.id)}}{% endif %}
<div id="logs" class="log {{'mt' if live}}" {{'hidden' if not last_logs}}>{% for l in last_logs %}<span class="line"><b>[{{l.timestamp[11:19]}}]</b> {{l.message}}</span>{% endfor %}</div></div>{% endif %}
<div class="card {{'mt' if live or last_logs}}"><h6>📅 تاریخچه رویدادها <span class="mut">({{events|length}})</span></h6>
{% if dl %}<div class="hero ok mb">{% if p.courier_img %}<img class="ph" src="/couriers/{{p.courier_img}}" alt="">{% else %}<div class="ph">👤</div>{% endif %}
<div><div class="ttl">✓ مرسوله تحویل گیرنده شده است</div>{% if p.courier_name %}<div class="nm">نامه‌رسان: {{p.courier_name}}</div>{% endif %}<small>تحویل در {{(p.delivered_at or '—')[:16]|replace('T',' ')}}</small></div></div>{% endif %}
{{days_list(days)}}</div></div>
<div><div class="card"><h6>ℹ️ اطلاعات مرسوله</h6><div class="mut" style="line-height:2.1">آخرین بررسی: <b>{{p.last_checked or '—'}}</b><br>آخرین موفقیت: <b>{{p.last_success or '—'}}</b><br>وضعیت توقف: <b>{{p.paused_reason or 'خیر'}}</b></div>{% if p.last_error %}<div class="alert bad mt"><b>آخرین خطا:</b><br>{{p.last_error}}</div>{% endif %}</div>
<div class="card mt"><h6>📊 تاریخچه بررسی‌ها</h6>{% for r in runs %}<div class="fb mut" style="padding:6px 0;border-bottom:1px solid var(--line)"><span>{{r.started_at[:16]}}</span><span class="bd {{'s' if r.success else 'm'}}">+{{r.new_events}}</span></div>{% else %}<span class="mut">—</span>{% endfor %}</div>
<form method="post" action="/parcel/{{p.id}}/delete" class="mt" onsubmit="return confirm('حذف کامل مرسوله؟')"><button class="btn d w100">🗑 حذف مرسوله</button></form></div></div>{% endblock %}
{% block scripts %}<script>
const P={{p.id}}, lg=$('#logs'), bn=$('#banner'), tb=$('#track');
let seen=0, pt=0, HANDLED=false;
function line(s){
  if(!lg) return;
  if(lg.hidden){lg.hidden=false; lg.innerHTML=''}
  lg.insertAdjacentHTML('beforeend',
    `<span class="line"><b>[${esc(s.t)}]</b> ${esc(s.msg)}</span>`);
  lg.scrollTop=lg.scrollHeight;
  if(bn){
    bn.textContent=s.msg;
    bn.className='alert'
      +(s.step==='waiting_captcha'?' warn':'')
      +(s.step==='submit'?' ok':'')
      +(['error','expired','captcha_wrong','timeout'].includes(s.step)?' bad':'');
  }
  stepper(P,s.step);
}
function stopPolling(){ if(pt){clearInterval(pt); pt=0;} }
function startPolling(){ if(!pt) pt=setInterval(poll,700); poll(); }
async function poll(){
  let d; try { d=await api('/api/status/'+P) } catch { return }
  const steps=d.steps||[];
  if(steps.length<seen) seen=0;
  for(let i=seen;i<steps.length;i++) line(steps[i]);
  seen=steps.length;
  const last=steps[steps.length-1];
  if(last){
    if(last.step==='waiting_captcha' && last.data && last.data.orig){
      showCap(P,last.data.orig,last.data.expires);
    } else if(last.step!=='submit'){
      hideCap(P);
    }
  }
  if(d.done && !d.running){
    stopPolling();
    hideCap(P);
    if(tb){tb.disabled=false; tb.textContent='🔄 رهگیری مجدد'}
    if(HANDLED) return;
    HANDLED=true;
    const term=steps.find(s=>['delivered','out_for_delivery','expired','captcha_wrong','timeout','error'].includes(s.step));
    if(term && ['delivered','out_for_delivery'].includes(term.step)){
      setTimeout(()=>location.reload(), 800);
    } else if(term && bn){
      const reason = (d.terminal_msg || d.last_error || term.msg || 'رهگیری ناموفق بود.');
      bn.className='alert bad';
      bn.innerHTML = '<b>⚠️ رهگیری ناموفق</b><br>' + esc(reason)
        + (d.last_error && d.last_error !== reason ? '<br><small class="mut">' + esc(d.last_error) + '</small>' : '');
    }
  }
}
if(tb){
  tb.onclick=async ()=>{
    HANDLED=false; seen=0; stopPolling();
    if(lg){lg.innerHTML=''; lg.hidden=false}
    hideCap(P);
    if(bn){bn.textContent='در حال شروع رهگیری...'; bn.className='alert'}
    tb.disabled=true; tb.innerHTML='<span class="spin"></span> در حال اجرا';
    try { await post(`/api/parcels/${P}/track`); startPolling(); }
    catch(e){
      toast(e.message,'err');
      tb.disabled=false; tb.textContent='🔄 رهگیری مجدد';
      if(bn){bn.textContent=e.message; bn.className='alert bad'}
    }
  };
}
api('/api/status/'+P).then(d=>{
  const last=(d.steps||[])[(d.steps||[]).length-1];
  if(d.running){
    if(lg){lg.innerHTML=''}
    if(tb){tb.disabled=true; tb.innerHTML='<span class="spin"></span> در حال اجرا'}
    startPolling();
  }else{
    seen=(d.steps||[]).length;
    HANDLED=true;
    if(last && last.step==='waiting_captcha' && last.data && last.data.orig){
      showCap(P,last.data.orig,last.data.expires);
    }
    if(tb){tb.disabled=false; tb.textContent='🔄 رهگیری مجدد'}
  }
}).catch(()=>{});
</script>{% endblock %}'''

ACCOUNT = r'''{% extends "base" %}{% block content %}{% from "m" import field %}
<div class="card auth"><h2>👤 حساب کاربری</h2>{% if saved %}<div class="alert ok mb">تغییرات ذخیره شد.</div>{% endif %}{% if error %}<div class="alert bad mb">{{error}}</div>{% endif %}
<form method="post" class="fm"><label>نام کاربری<input class="fc ltr" value="{{user.username}}" disabled></label>
{{field('نام و نام خانوادگی','full_name',user.full_name,'','text','required maxlength=100')}}
{{field('ایمیل یا شماره تلفن','contact',user.contact,'ltr','text','required maxlength=120')}}<hr style="margin:6px 0">
{{field('رمز فعلی (برای تغییر رمز)','current_password','','','password','autocomplete=current-password')}}
<div>{{field('رمز جدید (اختیاری)','new_password','','','password','minlength=8 autocomplete=new-password')}}<small>حداقل ۸ کاراکتر. رمزها با PBKDF2 هش می‌شوند و قابل خواندن نیستند.</small></div>
{{field('تکرار رمز جدید','new_password2','','','password','minlength=8 autocomplete=new-password')}}<button class="btn p w100">ذخیره تغییرات</button></form><hr>
<h6>🔑 کلید API</h6><p class="mut">با این کلید می‌توانید از طریق API به داده‌های خود دسترسی داشته باشید. هیچ‌کس (حتی مدیر) نمی‌تواند کلید شما را ببیند.</p>
<form method="post" action="/account/api-key" onsubmit="return confirm('کلید فعلی باطل و کلید جدید ساخته شود؟')"><button class="btn w w100">🔄 تولید کلید جدید</button></form>
{% if new_api_key %}<div class="alert mt" style="word-break:break-all"><b>کلید جدید شما (فقط یک بار نمایش داده می‌شود):</b><code class="ltr" style="display:block;margin-top:6px;padding:8px">{{new_api_key}}</code></div>{% endif %}</div>{% endblock %}'''

ADMIN_HOME = r'''{% extends "base" %}{% block content %}
<div class="fb fw mb"><h5 style="margin:0">⚙️ پنل مدیریت</h5><div class="fl"><a class="btn sm o" href="/admin/users">👥 کاربران</a><a class="btn sm o" href="/admin/logs">📋 لاگ‌ها</a><a class="btn sm o" href="/admin/debug">🐛 دیباگ</a></div></div>
<div class="grid st mb">
<div class="card stat b"><small>کاربران</small><b>{{stats.users}}</b><small>{{stats.admins}} مدیر</small></div>
<div class="card stat g"><small>مرسولات</small><b>{{stats.parcels}}</b></div><div class="card stat b"><small>رویدادها</small><b>{{stats.events}}</b></div>
<div class="card stat r"><small>خطاها</small><b>{{stats.errors}}</b></div><div class="card stat m"><small>حجم دیتابیس</small><b>{{stats.db}}</b></div>
<div class="card stat m"><small>نسخه</small><b>{{v}}</b><small>uptime: {{stats.uptime}}</small></div></div>
<div class="card"><h6>📊 خلاصه فعالیت کاربران</h6><div class="tw"><table><thead><tr><th>کاربر</th><th>نقش</th><th>مرسولات</th><th>فعال</th><th>تحویل‌شده</th><th>آخرین ورود</th></tr></thead><tbody>
{% for u in users %}<tr><td><b>{{u.full_name}}</b> <span class="mut ltr">@{{u.username}}</span></td><td><span class="bd {{RC.get(u.role,'m')}}">{{u.role}}</span></td><td>{{u.parcel_count}}</td><td>{{u.active_count}}</td><td>{{u.delivered_count}}</td><td class="ltr mut">{{u.last_login or '—'}}</td></tr>{% endfor %}
</tbody></table></div></div>{% endblock %}'''

ADMIN_USERS = r'''{% extends "base" %}{% block content %}
<div class="fb fw mb"><h5 style="margin:0">👥 کاربران</h5><a class="btn sm o" href="/admin">→ بازگشت</a></div>
<div class="card"><form class="fl mb"><input class="fc" style="flex:1;min-width:200px;margin:0" name="q" value="{{q}}" placeholder="جستجو (نام، نام کاربری، ایمیل/تلفن)"><button class="btn p">🔍 جستجو</button></form>
<div class="tw"><table><thead><tr><th>کاربر</th><th>نقش</th><th>وضعیت</th><th>تاریخ ثبت</th><th></th></tr></thead><tbody>
{% for u in users %}<tr><td><b>{{u.full_name}}</b> <span class="mut ltr">@{{u.username}}</span><small>{{u.contact}}</small></td><td><span class="bd {{RC.get(u.role,'m')}}">{{u.role}}</span></td>
<td><span class="bd {{'s' if u.active else 'm'}}">{{'فعال' if u.active else 'غیرفعال'}}</span></td><td class="ltr mut">{{u.created_at[:16]}}</td><td><a class="btn sm o" href="/admin/users/{{u.id}}">مدیریت</a></td></tr>
{% else %}<tr><td colspan="5" class="mut c">کاربری یافت نشد.</td></tr>{% endfor %}</tbody></table></div></div>{% endblock %}'''

ADMIN_USER = r'''{% extends "base" %}{% block content %}{% from "m" import field %}
<div class="fb fw mb"><h5 style="margin:0">👤 مدیریت کاربر: {{target.username}}</h5><a class="btn sm o" href="/admin/users">→ بازگشت</a></div>
{% if saved %}<div class="alert ok mb">ذخیره شد.</div>{% endif %}
<div class="row r84"><form method="post" class="card fm">{{field('نام و نام خانوادگی','full_name',target.full_name,'','text','required maxlength=100')}}
{{field('ایمیل یا تلفن','contact',target.contact,'ltr','text','required maxlength=120')}}
<label>نقش<select class="fc" name="role" {{'disabled' if user.role!='owner'}}>{% for r in ('user','admin','owner') %}<option {{'selected' if target.role==r}}>{{r}}</option>{% endfor %}</select></label>
{% if user.role!='owner' %}<small>فقط مالک می‌تواند نقش‌ها را تغییر دهد.</small>{% endif %}
<label>وضعیت<select class="fc" name="active"><option value="1" {{'selected' if target.active}}>فعال</option><option value="0" {{'selected' if not target.active}}>غیرفعال</option></select></label>
<button class="btn p">ذخیره</button></form>
<div><div class="card"><h6>🔑 کلید API</h6><p class="mut">می‌توانید کلید کاربر را باطل و کلید جدید بسازید.</p>
<form method="post" action="/admin/users/{{target.id}}/api-key" onsubmit="return confirm('کلید فعلی باطل شود؟')"><button class="btn w w100">🔄 تولید کلید جدید</button></form>
{% if new_api_key %}<div class="alert mt" style="word-break:break-all"><b>کلید جدید (فقط یک بار):</b><code class="ltr" style="display:block;margin-top:6px;padding:8px">{{new_api_key}}</code></div>{% endif %}</div>
{% if user.role=='owner' and target.id!=user.id %}<div class="card mt"><h6>🗑 حذف کاربر</h6><p class="mut">حذف کاربر تمام مرسولات، رویدادها و لاگ‌های او را نیز حذف می‌کند.</p>
<form method="post" action="/admin/users/{{target.id}}/delete" onsubmit="return confirm('این کاربر و تمام داده‌هایش حذف شود؟')"><button class="btn d w100">حذف کامل</button></form></div>{% endif %}</div></div>{% endblock %}'''

ADMIN_LOGS = r'''{% extends "base" %}{% block content %}
<div class="fb fw mb"><h5 style="margin:0">📋 لاگ‌های سیستم</h5><a class="btn sm o" href="/admin">→ بازگشت</a></div>
<form class="card fl mb" style="padding:14px"><input class="fc" style="flex:1;min-width:180px;margin:0;width:auto" name="q" value="{{q}}" placeholder="جستجو...">
<select class="fc" style="width:auto;margin:0" name="user_id"><option value="">همه کاربران</option>{% for u in users %}<option value="{{u.id}}" {{'selected' if uf==u.id|string}}>{{u.full_name}} ({{u.username}})</option>{% endfor %}</select>
<select class="fc" style="width:auto;margin:0" name="step"><option value="">همه مراحل</option>{% for s,n in step_counts %}<option value="{{s}}" {{'selected' if step==s}}>{{s}} ({{n}})</option>{% endfor %}</select>
<select class="fc" style="width:auto;margin:0" name="limit">{% for o in (100,500,1000,2000) %}<option value="{{o}}" {{'selected' if o==limit}}>حداکثر {{o}}</option>{% endfor %}</select><button class="btn p">🔍 فیلتر</button></form>
<div class="card" style="padding:0;overflow:hidden"><div class="tw"><table dir="ltr"><thead><tr><th>Time</th><th>User</th><th>Parcel</th><th>Step</th><th>Message</th></tr></thead><tbody>
{% for l in logs %}<tr><td class="ltr mut">{{l.timestamp[:19]}}</td><td>{% if l.username %}<span class="bd i">{{l.username}}</span>{% else %}<span class="mut">—</span>{% endif %}</td>
<td class="ltr mut">{{'#%s'%l.parcel_id if l.parcel_id else '—'}}</td><td><span class="bd {{BADGE.get(l.step,'m')}}">{{l.step}}</span></td><td dir="rtl">{{l.message|render_log_msg}}</td></tr>
{% else %}<tr><td colspan="5" class="mut c">هیچ لاگی یافت نشد.</td></tr>{% endfor %}</tbody></table></div></div>{% endblock %}'''

ADMIN_DEBUG = r'''{% extends "base" %}{% block content %}
<div class="fb fw mb"><h5 style="margin:0">🐛 دامپ‌های دیباگ</h5><a class="btn sm o" href="/admin">→ بازگشت</a></div>
<div class="card"><p class="mut">فایل‌های HTML/باینری ذخیره‌شده از اسکرپ‌های ناموفق (حداکثر {{keep}} فایل). ممکن است حاوی اطلاعات مرسولات باشند.</p>
{% if files %}<div class="tw"><table><thead><tr><th>Filename</th><th>Size</th><th>Modified</th><th></th></tr></thead><tbody>
{% for f in files %}<tr><td class="ltr">{{f.name}}</td><td>{{f.size}}</td><td class="ltr mut">{{f.mtime}}</td><td><a class="btn sm o" href="/debug/{{f.name}}" target="_blank">نمایش</a></td></tr>{% endfor %}</tbody></table></div>
{% else %}<p class="mut">هیچ فایلی موجود نیست.</p>{% endif %}</div>{% endblock %}'''

NOTFOUND = r'''{% extends "base" %}{% block content %}<div class="card empty" style="max-width:520px;margin:40px auto"><div class="i">🔍</div><h5>{{title}}</h5>
<p class="mut">این صفحه وجود ندارد یا دسترسی به آن مجاز نیست.</p><a class="btn p" href="/">🏠 بازگشت به صفحه اصلی</a></div>{% endblock %}'''

DOCS_PAGE = r"""{% extends "base" %}{% block content %}
<div class="fb fw mb"><h5 style="margin:0">📘 مستندات API</h5><a class="btn sm o" href="/account">🔑 دریافت کلید API</a></div>
<div class="card mb"><h6>شروع کار</h6>
<p class="mut">آدرس پایه: <code>{{base}}</code> — همه پاسخ‌ها JSON هستند. هر درخواست باید با کلید API شخصی شما احراز هویت شود؛ کلید را از صفحه حساب کاربری بسازید (فقط یک‌بار نمایش داده می‌شود). مرورگرِ واردشده بدون کلید هم کار می‌کند.</p>
<pre class="code">Authorization: Bearer YOUR_API_KEY</pre>
<p class="mut">خطاها همیشه به شکل <code>{"ok": false, "error": "پیام"}</code> و با کد وضعیت ۴۰۰ / ۴۰۱ / ۴۰۴ / ۴۰۹ برمی‌گردند. هر کاربر فقط به مرسولات خودش دسترسی دارد. مراحل رهگیری (step): <code>start loading captcha waiting_captcha submit loaded delivered out_for_delivery expired timeout captcha_wrong error end</code></p></div>
<div class="card mb"><h6>مراحل کامل یک رهگیری</h6><ol class="mut" style="padding-inline-start:20px;margin:0">
{% for t,c in flow %}<li style="margin-bottom:12px">{{t}}{% if c %}<pre class="code">{{c}}</pre>{% endif %}</li>{% endfor %}</ol></div>
{% for e in eps %}<div class="card mb"><div class="fl"><span class="bd {{'i' if e.m=='GET' else 's' if e.m=='POST' else 'd'}}">{{e.m}}</span><code class="ltr">{{e.p}}</code></div>
<p>{{e.d}}</p>{% if e.body %}<small>بدنهٔ درخواست (JSON)</small><pre class="code">{{e.body}}</pre>{% endif %}
<small>نمونهٔ پاسخ</small><pre class="code">{{e.resp}}</pre>{% if e.n %}<small>{{e.n}}</small>{% endif %}<small>نمونهٔ curl</small><pre class="code">{{e.curl}}</pre></div>{% endfor %}{% endblock %}"""

CARD = r"""{% from "m" import cap, sp, badges %}
{% set ex = p.paused_reason == 'expired' %}{% set dl = p.delivered or p.paused_reason == 'delivered' %}
<div class="card" id="p{{p.id}}">
<div class="fb fw"><div><div class="num">{{p.tracking_number}}</div><div class="fl mt2">{{badges(p,dl,ex)}}</div></div>
<div class="fl">{% if not dl and not ex %}<button class="btn p sm track" data-id="{{p.id}}">رهگیری</button>{% endif %}
<a class="btn o sm" href="/parcel/{{p.id}}">جزئیات</a><button class="btn d sm del" data-id="{{p.id}}">حذف</button></div></div>
{% if dl or p.last_desc %}<div class="hero {{'ok' if dl}} click" data-id="{{p.id}}" title="مشاهده همه رویدادها">
{% if p.courier_img %}<img class="ph" src="/couriers/{{p.courier_img}}" loading="lazy" alt="">{% else %}<div class="ph">{{'👤' if dl else '📦'}}</div>{% endif %}
<div><div class="ttl">{% if dl %}✓ مرسوله تحویل گیرنده شده است{% elif p.courier_name %}🛵 مرسوله در دست نامه‌رسان است{% else %}📦 آخرین وضعیت{% endif %}</div>
{% if p.courier_name %}<div class="nm">{{p.courier_name}}</div>{% endif %}{% if not dl and p.last_desc %}<div class="ds">{{p.last_desc}}</div>{% endif %}
<small>{% if dl %}تحویل در {{(p.delivered_at or '—')[:16]|replace('T',' ')}}{% else %}{{p.last_date or ''}}{% endif %} · مشاهده همه رویدادها</small></div></div>{% endif %}
{% if ex %}<div class="alert mut mt2">این مرسوله بیش از ۶ ماه پیش ثبت شده و از سامانه پست قابل رهگیری نیست.</div>
{% elif not dl %}{% if p.last_error %}<div class="alert mt bad">⚠️ آخرین خطا: {{p.last_error}}</div>{% endif %}<div class="alert mt" id="st{{p.id}}" hidden></div>{{sp(p.id)}}{{cap(p.id)}}{% endif %}
</div>"""

app.jinja_env.loader = DictLoader(dict(
    docs=DOCS_PAGE, base=BASE, m=MACROS, login=LOGIN, register=REGISTER,
    index=INDEX, detail=DETAIL, account=ACCOUNT, card=CARD,
    admin_home=ADMIN_HOME, admin_users=ADMIN_USERS, admin_user=ADMIN_USER,
    admin_logs=ADMIN_LOGS, admin_debug=ADMIN_DEBUG, notfound=NOTFOUND,
))
app.jinja_env.globals["BADGE"] = BADGE


# ─────────────────────────── context & filters ───────────────────────────
@app.context_processor
def ctx():
    return {"user": current_user(), "v": VERSION}


@app.template_filter("render_log_msg")
def render_log_msg(m):
    return Markup(re.sub(
        r"\[debug/([A-Za-z0-9_.\-]+\.(?:html|bin|png|jpg|jpeg|gif|txt))\]",
        r'<a href="/debug/\1" target="_blank" class="dbg">[debug/\1]</a>',
        str(escape(m or ""))))


# ─────────────────────────── error handlers ───────────────────────────
@app.errorhandler(401)
@app.errorhandler(403)
@app.errorhandler(404)
def http_error(e):
    msg = {401: "احراز هویت لازم است.", 403: "دسترسی مجاز نیست.", 404: "پیدا نشد."}[e.code]
    if request.path.startswith("/api/"):
        return jsonify(ok=False, error=msg), e.code
    return (redirect(url_for("login")) if e.code == 401
            else render_template("notfound", title=msg)), (302 if e.code == 401 else e.code)


# ─────────────────────────── public pages ───────────────────────────
@app.get("/healthz")
def healthz():
    return jsonify(ok=True, v=VERSION)


@app.get("/api/username-available")
def username_available():
    u = (request.args.get("u") or "").strip().lower()
    return jsonify(available=bool(re.fullmatch(r"[a-z0-9_]{3,32}", u))
                   and not Q("SELECT 1 FROM users WHERE username=?", u, one=True))


@app.route("/register", methods=["GET", "POST"])
def register():
    err = None
    if request.method == "POST":
        f = request.form
        un, fn, ct, pw = (f.get("username", "").strip().lower(),
                          f.get("full_name", "").strip(),
                          f.get("contact", "").strip(),
                          f.get("password", ""))
        err = next((m for bad_, m in (
            (not re.fullmatch(r"[a-z0-9_]{3,32}", un), "نام کاربری باید ۳ تا ۳۲ کاراکتر انگلیسی/عدد باشد."),
            (not fn or len(fn) > 100, "نام و نام خانوادگی الزامی است."),
            (not ct or len(ct) > 120, "ایمیل یا شماره تلفن الزامی است."),
            (len(pw) < 8, "رمز عبور باید حداقل ۸ کاراکتر باشد."),
            (pw != f.get("password2"), "رمزها یکسان نیستند.")) if bad_), None)
        if not err:
            try:
                with db() as c:
                    role = "user" if c.execute("SELECT 1 FROM users LIMIT 1").fetchone() else "owner"
                    uid = c.execute(
                        "INSERT INTO users(username,full_name,contact,password_hash,role,active,created_at) "
                        "VALUES(?,?,?,?,?,1,?)",
                        (un, fn, ct, generate_password_hash(pw, method="pbkdf2:sha256:600000"),
                         role, ts())).lastrowid
                session.update(uid=uid)
                session.permanent = True
                return redirect(url_for("index"))
            except sqlite3.IntegrityError:
                err = "این نام کاربری قبلاً گرفته شده است."
    return render_template("register", error=err)


@app.route("/login", methods=["GET", "POST"])
def login():
    err = None
    if request.method == "POST":
        r = Q("SELECT id,password_hash,active FROM users WHERE username=?",
              request.form.get("username", "").strip().lower(), one=True)
        if r and r["active"] and check_password_hash(r["password_hash"], request.form.get("password", "")):
            session.update(uid=r["id"])
            session.permanent = True
            X("UPDATE users SET last_login=? WHERE id=?", ts(), r["id"])
            nxt = request.args.get("next", "")
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("index"))
        err = "نام کاربری یا رمز عبور اشتباه است."
    return render_template("login", error=err)


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/account", methods=["GET", "POST"])
@guard()
def account():
    saved = err = None
    if request.method == "POST":
        f = request.form
        fn, ct = f.get("full_name", "").strip(), f.get("contact", "").strip()
        cur, new = f.get("current_password", ""), f.get("new_password", "")
        if not fn:
            err = "نام الزامی است."
        elif new and (len(new) < 8 or new != f.get("new_password2")):
            err = "رمز جدید باید حداقل ۸ کاراکتر و یکسان باشد."
        elif new and not check_password_hash(
                Q("SELECT password_hash FROM users WHERE id=?", g.u["id"], one=True)[0], cur):
            err = "رمز فعلی اشتباه است."
        else:
            X("UPDATE users SET full_name=?,contact=?" + (",password_hash=?" if new else "") + " WHERE id=?",
              fn, ct,
              *([generate_password_hash(new, method="pbkdf2:sha256:600000")] if new else []),
              g.u["id"])
            saved = True
            g.pop("_user")
    return render_template("account", saved=saved, error=err, new_api_key=None)


def rotate_key(uid):
    key = "ipt_" + secrets.token_urlsafe(30)
    X("UPDATE users SET api_key_hash=?,api_key_created_at=? WHERE id=?", sha(key), ts(), uid)
    return key


@app.post("/account/api-key")
@guard()
def account_key():
    return render_template("account", saved=None, error=None, new_api_key=rotate_key(g.u["id"]))


# ─────────────────────────── delivery-expiry helper ───────────────────────────
def is_delivery_expired(r, now):
    try:
        if not (is_done(r) and r["delivered_at"]):
            return False
        t = datetime.fromisoformat(r["delivered_at"])
        if t.tzinfo is None:
            t = t.replace(tzinfo=TZ)
        m = t.month - 1 + 6
        y, m = t.year + m // 12, m % 12 + 1
        dim = [31, 29 if y % 4 == 0 and (y % 100 or y % 400 == 0) else 28,
               31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]
        return now >= t.replace(year=y, month=m, day=min(t.day, dim))
    except Exception:
        return False


def group_by_day(events):
    days = []
    for e in map(dict, events):
        k = e.get("date_str") or "—"
        if not days or days[-1]["date"] != k:
            days.append({"date": k, "events": []})
        days[-1]["events"].append(e)
    return days


# ─────────────────────────── main pages ───────────────────────────
@app.get("/")
@guard()
def index():
    now = datetime.now(TZ)
    sub = lambda col: f"(SELECT {col} FROM events e WHERE e.parcel_id=p.id ORDER BY {EV} LIMIT 1)"
    rows = Q(f"SELECT p.*,{sub('date_str')} last_date,{sub('description')} last_desc "
             f"FROM parcels p WHERE p.user_id=? ORDER BY p.id DESC", g.u["id"])
    return render_template("index",
                           parcels=[{**dict(r), "delivered_expired": is_delivery_expired(r, now)}
                                    for r in rows])


@app.get("/parcel/<int:pid>")
@guard()
def parcel_detail(pid):
    p = get_parcel(pid)
    events = Q(f"SELECT * FROM events WHERE parcel_id=? ORDER BY {EV}", pid)
    return render_template("detail", p=dict(p), events=events, days=group_by_day(events),
                           runs=Q("SELECT * FROM runs WHERE parcel_id=? ORDER BY id DESC LIMIT 30", pid),
                           last_logs=Q("SELECT * FROM logs WHERE parcel_id=? ORDER BY id DESC LIMIT 50", pid)[::-1])


def delete_parcel(pid):
    with LOCK:
        if pid in ACTIVE:
            return False
        RUNS.pop(pid, None)
    X("DELETE FROM parcels WHERE id=?", pid)
    X("DELETE FROM logs WHERE parcel_id=?", pid)
    return True


@app.post("/parcel/<int:pid>/delete")
@guard()
def delete_page(pid):
    get_parcel(pid)
    delete_parcel(pid) or abort(409, "ابتدا صبر کنید تا رهگیری تمام شود.")
    return redirect(url_for("index"))


# ─────────────────────────── admin ───────────────────────────
def fmt_bytes(n):
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} B" if u == "B" else f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} TB"


def fmt_dur(s):
    d, r = divmod(int(max(0, s)), 86400)
    h, r = divmod(r, 3600)
    m, s = divmod(r, 60)
    return f"{d}d {h}h {m}m" if d else f"{h}h {m}m" if h else f"{m}m {s}s" if m else f"{s}s"


@app.get("/admin")
@guard(admin=True)
def admin_home():
    users = [dict(u) for u in Q("""SELECT u.id,u.username,u.full_name,u.role,u.active,u.last_login,
        (SELECT COUNT(*) FROM parcels WHERE user_id=u.id) parcel_count,
        (SELECT COUNT(*) FROM parcels WHERE user_id=u.id AND paused=0) active_count,
        (SELECT COUNT(*) FROM parcels WHERE user_id=u.id AND delivered=1) delivered_count
        FROM users u ORDER BY (u.role='owner') DESC,(u.role='admin') DESC,u.id""")]
    cnt = lambda t, w="": Q(f"SELECT COUNT(*) FROM {t} {w}", one=True)[0]
    stats = dict(users=len(users),
                 admins=sum(u["role"] in ADMINS for u in users),
                 parcels=cnt("parcels"), events=cnt("events"),
                 errors=cnt("logs", "WHERE step IN ('error','captcha_wrong','timeout','expired')"),
                 db=fmt_bytes(DB_PATH.stat().st_size if DB_PATH.exists() else 0),
                 uptime=fmt_dur((datetime.now(TZ) - STARTED).total_seconds()))
    return render_template("admin_home", users=users, stats=stats)


@app.get("/admin/users")
@guard(admin=True)
def admin_users():
    q = (request.args.get("q") or "").strip()[:100]
    rows = Q("SELECT * FROM users WHERE username LIKE ?1 OR full_name LIKE ?1 OR contact LIKE ?1 "
             "ORDER BY (role='owner') DESC,(role='admin') DESC,id", f"%{q}%")
    return render_template("admin_users", users=[dict(r) for r in rows], q=q)


def user_page(uid, **kw):
    r = Q("SELECT * FROM users WHERE id=?", uid, one=True) or abort(404)
    if r["role"] == "owner" and g.u["role"] != "owner":
        abort(403)
    return render_template("admin_user", target=dict(r), **{"saved": None, "new_api_key": None, **kw})


@app.route("/admin/users/<int:uid>", methods=["GET", "POST"])
@guard(admin=True)
def admin_user(uid):
    saved = False
    if request.method == "POST":
        user_page(uid)
        f, role = request.form, request.form.get("role")
        owner = g.u["role"] == "owner" and role in ("user", "admin", "owner")
        X("UPDATE users SET full_name=?,contact=?,active=?" + (",role=?" if owner else "") + " WHERE id=?",
          f.get("full_name", "").strip(), f.get("contact", "").strip(),
          int(f.get("active") == "1"), *([role] if owner else []), uid)
        saved = True
    return user_page(uid, saved=saved)


@app.post("/admin/users/<int:uid>/api-key")
@guard(admin=True)
def admin_user_key(uid):
    user_page(uid)
    return user_page(uid, new_api_key=rotate_key(uid))


@app.post("/admin/users/<int:uid>/delete")
@guard(admin=True)
def admin_user_delete(uid):
    if g.u["role"] != "owner" or uid == g.u["id"]:
        abort(403)
    X("DELETE FROM users WHERE id=?", uid)
    return redirect(url_for("admin_users"))


@app.get("/admin/logs")
@guard(admin=True)
def admin_logs():
    a = request.args
    step, q, uf = a.get("step", "").strip()[:50], a.get("q", "").strip()[:100], a.get("user_id", "").strip()
    limit = max(20, min(int(a["limit"]) if a.get("limit", "").isdigit() else 500, 2000))
    w, p = [], []
    if step:
        w.append("l.step=?"); p.append(step)
    if uf.isdigit():
        w.append("l.user_id=?"); p.append(int(uf))
    if q:
        w.append("(l.message LIKE ? OR p.tracking_number LIKE ?)"); p.extend([f"%{q}%"] * 2)
    rows = Q("SELECT l.*,u.username,p.tracking_number FROM logs l "
             "LEFT JOIN users u ON u.id=l.user_id LEFT JOIN parcels p ON p.id=l.parcel_id"
             + (" WHERE " + " AND ".join(w) if w else "") + " ORDER BY l.id DESC LIMIT ?", *p, limit)
    return render_template("admin_logs", logs=[dict(r) for r in rows], q=q, step=step, uf=uf, limit=limit,
                           step_counts=[tuple(r) for r in Q("SELECT step,COUNT(*) n FROM logs GROUP BY step ORDER BY n DESC")],
                           users=[dict(r) for r in Q("SELECT id,username,full_name FROM users ORDER BY full_name")])


@app.get("/admin/debug")
@guard(admin=True)
def admin_debug():
    files = [{"name": f.name, "size": fmt_bytes(f.stat().st_size),
              "mtime": datetime.fromtimestamp(f.stat().st_mtime, TZ).strftime("%Y-%m-%d %H:%M")}
             for f in sorted(DEBUG_DIR.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True)
             if f.is_file() and f.suffix in (".html", ".bin", ".svg", ".png", ".jpg", ".jpeg", ".gif", ".txt")]
    return render_template("admin_debug", files=files, keep=DEBUG_KEEP)


# ─────────────────────────── file serving ───────────────────────────
@app.get("/captchas/<path:name>")
def captcha_file(name):
    if not current_user():
        abort(401)
    ext = Path(name).suffix.lower()
    mimetype = {".svg": "image/svg+xml", ".png": "image/png",
                ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                ".gif": "image/gif"}.get(ext, "application/octet-stream")
    resp = send_from_directory(str(CAPTCHA_DIR), name, max_age=0, mimetype=mimetype)
    resp.headers["Cache-Control"] = "no-store, max-age=0"
    return resp


@app.get("/couriers/<path:name>")
def courier_file(name):
    if not current_user():
        abort(401)
    return send_from_directory(str(COURIER_DIR), name, max_age=86400)


@app.get("/debug/<name>")
@guard(admin=True)
def debug_file(name):
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.(html|bin|png|jpg|jpeg|gif|svg|txt)", name) or ".." in name:
        abort(404)
    return send_from_directory(str(DEBUG_DIR), name, max_age=0,
                               as_attachment=name.endswith((".bin", ".svg")))


# ─────────────────────────── API ───────────────────────────
API = dict(api=True)
bad = lambda m, c=400: (jsonify(ok=False, error=m), c)


@app.get("/api/parcels")
@guard(**API)
def api_list():
    return jsonify([dict(r) for r in Q("SELECT * FROM parcels WHERE user_id=? ORDER BY id DESC", g.u["id"])])


@app.post("/api/parcels")
@guard(**API)
def api_add():
    d = request.get_json(silent=True) or request.form.to_dict()
    number = str(d.get("tracking_number", "")).strip()
    label = str(d.get("label", "")).strip()[:200]
    if not re.fullmatch(r"\d{13,24}", number):
        return bad("شماره مرسوله باید ۱۳ تا ۲۴ رقم باشد.")
    try:
        pid = X("INSERT INTO parcels(user_id,tracking_number,label,created_at) VALUES(?,?,?,?)",
                g.u["id"], number, label or None, ts())
    except sqlite3.IntegrityError:
        return bad("این مرسوله قبلاً ثبت شده است.", 409)
    start_tracking(pid, number, g.u["id"])
    return jsonify(ok=True, parcel_id=pid, tracking_number=number)


@app.get("/api/parcels/<int:pid>/card")
@guard(**API)
def api_parcel_card(pid):
    """Render one card using the same template the home page uses."""
    now = datetime.now(TZ)
    sub = lambda col: f"(SELECT {col} FROM events e WHERE e.parcel_id=p.id ORDER BY {EV} LIMIT 1)"
    r = Q(f"SELECT p.*,{sub('date_str')} last_date,{sub('description')} last_desc "
          f"FROM parcels p WHERE p.id=?", pid, one=True)
    if not own(r, g.u):
        abort(404)
    p = {**dict(r), "delivered_expired": is_delivery_expired(r, now)}
    return jsonify(ok=True, html=render_template("card", p=p))


@app.get("/api/parcels/<int:pid>")
@guard(**API)
def api_get(pid):
    p = get_parcel(pid)
    return jsonify(parcel=dict(p),
                   events=[dict(r) for r in Q(f"SELECT * FROM events WHERE parcel_id=? ORDER BY {EV}", pid)],
                   runs=[dict(r) for r in Q("SELECT * FROM runs WHERE parcel_id=? ORDER BY id DESC LIMIT 30", pid)])


@app.get("/api/parcels/<int:pid>/delivery")
@guard(**API)
def api_delivery(pid):
    p = get_parcel(pid)
    return jsonify(ok=True, delivered=is_done(p), tracking_number=p["tracking_number"],
                   label=p["label"], courier_name=p["courier_name"], courier_img=p["courier_img"],
                   delivered_at=p["delivered_at"],
                   days=group_by_day(Q(f"SELECT * FROM events WHERE parcel_id=? ORDER BY {EV}", pid)))


@app.delete("/api/parcels/<int:pid>")
@guard(**API)
def api_delete(pid):
    get_parcel(pid)
    return jsonify(ok=True) if delete_parcel(pid) else bad("این مرسوله در حال رهگیری است.", 409)


@app.post("/api/parcels/<int:pid>/track")
@guard(**API)
def api_track(pid):
    p = get_parcel(pid)
    if is_done(p):
        return bad("این مرسوله قبلاً تحویل گیرنده شده است.", 409)
    if is_exp(p):
        return bad("اطلاعات این مرسوله منقضی شده است.", 409)
    X("UPDATE parcels SET paused=0, paused_reason=NULL WHERE id=?", pid)
    if not start_tracking(pid, p["tracking_number"], p["user_id"]):
        return bad("این مرسوله هم‌اکنون در حال رهگیری است؛ چند ثانیه دیگر صبر کنید.", 409)
    return jsonify(ok=True, message="رهگیری آغاز شد.")


@app.post("/api/parcels/<int:pid>/captcha")
@guard(**API)
def api_captcha(pid):
    get_parcel(pid)
    code = str((request.get_json(silent=True) or {}).get("code", "")).strip()
    if not re.fullmatch(r"\d{4}", code):
        return bad("کد امنیتی باید دقیقاً چهار رقم باشد.")
    with LOCK:
        ev = CAP_EV.get(pid)
        if pid not in ACTIVE or ev is None or ev.is_set():
            return bad("در حال حاضر کپچایی برای این مرسوله منتظر پاسخ نیست.", 409)
        CAP_CODE[pid] = code
        ev.set()
    return jsonify(ok=True, message="کد دریافت شد.")


def _state_for_api(pid):
    with LOCK:
        st = RUNS.get(pid)
        if not st:
            return {"running": False, "done": True, "steps": [], "terminal": None,
                    "latest_step": "", "latest_msg": "", "terminal_msg": "",
                    "captcha_orig": None, "captcha_expires": None}
        steps = list(st.steps)
        last = steps[-1] if steps else {}
        wc = last.get("step") == "waiting_captcha"
        data = last.get("data") or {}
        term_msg = ""
        if st.done:
            for s in steps:
                if s.get("step") in ("expired", "timeout", "captcha_wrong", "error"):
                    term_msg = s.get("msg") or s.get("step") or ""
                    break
        return {"running": st.running, "done": st.done, "steps": steps,
                "terminal": terminal(steps) if st.done else None,
                "latest_step": last.get("step", ""), "latest_msg": last.get("msg", ""),
                "terminal_msg": term_msg,
                "captcha_orig": data.get("orig") if wc else None,
                "captcha_expires": data.get("expires") if wc else None}


@app.get("/api/status/<int:pid>")
@guard(**API)
def api_status(pid):
    p = get_parcel(pid)
    s = _state_for_api(pid)
    s["last_error"] = p["last_error"] or ""
    return jsonify(s)


@app.get("/api/active_status")
@guard(**API)
def api_active_status():
    with LOCK:
        ids = set(RUNS.keys()) | ACTIVE
    if not ids:
        return jsonify({})
    qmarks = ",".join("?" * len(ids))
    owners = {r[0]: r[1] for r in Q(f"SELECT id,user_id FROM parcels WHERE id IN ({qmarks})", *ids)}
    errs = {r[0]: r[1] for r in Q(f"SELECT id,last_error FROM parcels WHERE id IN ({qmarks})", *ids)}
    out = {}
    for pid in ids:
        if pid not in owners:
            continue
        if g.u["role"] not in ADMINS and owners[pid] != g.u["id"]:
            continue
        s = _state_for_api(pid)
        out[str(pid)] = {"running": s["running"], "done": s["done"], "terminal": s["terminal"],
                         "latest_step": s["latest_step"], "latest_msg": s["latest_msg"],
                         "terminal_msg": s.get("terminal_msg", ""),
                         "last_error": errs.get(pid) or "",
                         "captcha_orig": s["captcha_orig"], "captcha_expires": s["captcha_expires"],
                         "step_count": len(s["steps"])}
    return jsonify(out)


# ─────────────────────────── docs page ───────────────────────────
PARCEL = {"id": 16, "user_id": 1, "tracking_number": "609480527400017780003114", "label": "سفارش کتاب",
          "created_at": "2026-12-20T13:12:08+03:30", "last_checked": "2026-12-20T13:12:14+03:30",
          "last_success": "2026-12-20T13:12:14+03:30", "last_error": None, "paused": 0,
          "paused_reason": None, "delivered": 0, "delivered_at": None, "courier_name": None,
          "courier_img": None}
EVENT = {"id": 5, "parcel_id": 16, "date_str": "شنبه 28 آذر ماه 1405", "time_str": "21:01", "seq": "5",
         "description": "مرسوله رهسپار شد.", "location": "آذربايجان شرقي،تبريز",
         "first_seen": "2026-12-20T13:12:14+03:30"}
DAYS = [{"date": "شنبه 28 آذر ماه 1405", "events": [EVENT]}]
STEPS = {"running": True, "done": False,
         "steps": [{"step": "waiting_captcha", "msg": "لطفاً کد امنیتی تصویر را وارد کنید.",
                    "t": "13:12:09",
                    "data": {"orig": "captcha_16_1766222529000.png", "timeout": 300,
                             "expires": "2026-12-20T13:17:09+03:30"}}],
         "terminal": None, "latest_step": "waiting_captcha",
         "latest_msg": "لطفاً کد امنیتی تصویر را وارد کنید.",
         "terminal_msg": "",
         "captcha_orig": "captcha_16_1766222529000.png",
         "captcha_expires": "2026-12-20T13:17:09+03:30"}
NUM = {"tracking_number": PARCEL["tracking_number"], "label": "سفارش کتاب"}
DOCS = [
    ("GET", "/api/parcels", "فهرست مرسولات شما، جدیدترین اول.", None, [PARCEL], None),
    ("POST", "/api/parcels",
     "افزودن مرسوله و شروع خودکار رهگیری. tracking_number الزامی و ۱۳ تا ۲۴ رقم است؛ "
     "label اختیاری (حداکثر ۲۰۰ نویسه). فرم‌دیتا هم پذیرفته می‌شود.",
     NUM, {"ok": True, "parcel_id": 16, "tracking_number": PARCEL["tracking_number"]},
     "۴۰۰: شماره نامعتبر · ۴۰۹: مرسوله قبلاً ثبت شده"),
    ("GET", "/api/parcels/{id}", "اطلاعات مرسوله، همه رویدادها (جدیدترین اول) و ۳۰ بررسی اخیر.",
     None,
     {"parcel": PARCEL, "events": [EVENT],
      "runs": [{"id": 1, "parcel_id": 16, "started_at": "2026-12-20T13:12:08+03:30",
                "finished_at": "2026-12-20T13:12:14+03:30", "success": 1, "error": None, "new_events": 5}]},
     "۴۰۴: مرسوله پیدا نشد"),
    ("GET", "/api/parcels/{id}/delivery",
     "رویدادها به تفکیک روز به‌همراه وضعیت تحویل و اطلاعات نامه‌رسان؛ "
     "برای مرسولات تحویل‌نشده هم کار می‌کند (delivered=false).",
     None,
     {"ok": True, "delivered": False, "tracking_number": PARCEL["tracking_number"], "label": "سفارش کتاب",
      "courier_name": None, "courier_img": None, "delivered_at": None, "days": DAYS}, None),
    ("POST", "/api/parcels/{id}/track", "شروع رهگیری دستی. پس از آن وضعیت را با /api/status/{id} بخوانید.",
     None, {"ok": True, "message": "رهگیری آغاز شد."},
     "۴۰۹: تحویل‌شده، منقضی یا هم‌اکنون در حال رهگیری"),
    ("POST", "/api/parcels/{id}/captcha",
     "ارسال کد چهار رقمی تصویر امنیتی، فقط وقتی آخرین مرحله waiting_captcha است "
     "(مهلت پیش‌فرض ۳۰۰ ثانیه).",
     {"code": "1234"}, {"ok": True, "message": "کد دریافت شد."},
     "۴۰۰: کد باید ۴ رقم باشد · ۴۰۹: کپچایی در انتظار نیست"),
    ("GET", "/api/status/{id}",
     "وضعیت زندهٔ آخرین اجرا و همهٔ مراحل آن. وقتی done=true و running=false شد، رهگیری تمام شده است. "
     "اگر آخرین مرحله waiting_captcha باشد، تصویر را از /captchas/{data.orig} بگیرید.",
     None, STEPS, None),
    ("GET", "/api/active_status",
     "وضعیت خلاصهٔ همهٔ اجراهای جاری (کلید = شناسهٔ مرسوله). terminal یکی از "
     "delivered / expired / error / timeout / captcha_wrong یا null است.",
     None,
     {"16": {"running": True, "done": False, "terminal": None,
             "latest_step": "waiting_captcha", "latest_msg": "لطفاً کد امنیتی تصویر را وارد کنید.",
             "terminal_msg": "",
             "captcha_orig": "captcha_16_1766222529000.png",
             "captcha_expires": "2026-12-20T13:17:09+03:30",
             "last_error": "", "step_count": 3}}, None),
    ("DELETE", "/api/parcels/{id}", "حذف کامل مرسوله با رویدادها و لاگ‌هایش.",
     None, {"ok": True}, "۴۰۹: مرسوله در حال رهگیری است"),
    ("GET", "/captchas/{filename}",
     "دانلود تصویر کپچا (SVG/PNG/JPG/GIF)؛ filename همان data.orig است. "
     "برای مرورگرِ واردشده با کوکی هم کار می‌کند.",
     None, "(فایل تصویر)", None),
    ("GET", "/healthz", "بررسی سلامت سرویس؛ نیازی به احراز هویت ندارد.",
     None, {"ok": True, "v": VERSION}, None),
    ("GET", "/api/username-available?u=ali_01",
     "بررسی آزاد بودن نام کاربری؛ نیازی به احراز هویت ندارد.", None, {"available": True}, None),
]
FLOW = [
    ("کلید API را از صفحه «حساب کاربری» بسازید و جایگزین YOUR_API_KEY کنید.", None),
    ("مرسوله را اضافه کنید؛ parcel_id را نگه دارید.", ("POST", "/api/parcels", NUM)),
    ("هر ۱ تا ۲ ثانیه وضعیت را بخوانید تا آخرین مرحله waiting_captcha شود و data.orig را بردارید.",
     ("GET", "/api/status/16", None)),
    ("تصویر کپچا را دانلود و بخوانید.", ("GET", "/captchas/captcha_16_1766222529000.png", "captcha.png")),
    ("کد چهار رقمی را ارسال کنید.", ("POST", "/api/parcels/16/captcha", {"code": "1234"})),
    ("وقتی done=true شد، نتیجه را بگیرید.", ("GET", "/api/parcels/16", None)),
]


def curl(base, m, p, b=None):
    url = base + p.replace("{id}", "16")
    cmd = "curl" + ("" if m == "GET" else " -X " + m) + f' "{url}" -H "Authorization: Bearer YOUR_API_KEY"'
    if isinstance(b, str):
        return cmd + " -o " + b
    return cmd + (" -H 'Content-Type: application/json' -d '" + json.dumps(b, ensure_ascii=False) + "'" if b else "")


@app.get("/docs")
@guard()
def docs():
    base = request.host_url.rstrip("/")
    fx = lambda o: o if isinstance(o, str) else json.dumps(o, ensure_ascii=False, indent=2)
    eps = [dict(m=m, p=p, d=d, body=fx(b) if b else None, resp=fx(r), n=n, curl=curl(base, m, p, b))
           for m, p, d, b, r, n in DOCS]
    return render_template("docs", base=base, eps=eps,
                           flow=[(t, curl(base, *c) if c else None) for t, c in FLOW])


# ─────────────────────────── bootstrap ───────────────────────────
def bootstrap():
    init_db()
    # Clean stale captchas (any extension) older than the timeout.
    cut = time.time() - CAPTCHA_TIMEOUT
    for f in CAPTCHA_DIR.glob("captcha_*"):
        try:
            if f.is_file() and f.stat().st_mtime < cut:
                f.unlink(missing_ok=True)
        except OSError:
            pass
    prune_solved()
    with LOCK:
        for _pid in list(RUNS):
            if not RUNS[_pid].running:
                RUNS.pop(_pid, None)
    if not scheduler.running and not HOURLY_DISABLED:
        scheduler.add_job(hourly_job, CronTrigger(minute=0, timezone=TZ), id="hourly",
                          max_instances=1, coalesce=True, misfire_grace_time=300,
                          replace_existing=True)
        scheduler.start()
        atexit.register(lambda: scheduler.running and scheduler.shutdown(wait=False))
    print(f"Iran-Post-Tracker v{VERSION} : http://{HOST}:{PORT}  |  db={DB_PATH}"
          + ("  |  auto-captcha=ON" if AUTO_CAPTCHA else "  |  auto-captcha=OFF")
          + ("  |  hourly=OFF" if HOURLY_DISABLED else ""))


if __name__ == "__main__":
    bootstrap()
    app.run(host=HOST, port=PORT, debug=False, threaded=True, use_reloader=False)
