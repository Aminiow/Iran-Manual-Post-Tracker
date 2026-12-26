scheduler = BackgroundScheduler(timezone=TZ, daemon=True)


MANUAL_WAVE = {"active": False, "stop": False, "total": 0, "done": 0,
               "started_at": None, "finished_at": None}


def _seconds_to_next_hourly():
    """Seconds until the next hourly job, or None if scheduler isn't running."""
    if not scheduler.running:
        return None
    try:
        job = scheduler.get_job("hourly")
        nrt = getattr(job, "next_run_time", None)
        if nrt is None:
            return None
        return max(0, int((nrt - datetime.now(TZ)).total_seconds()))
    except Exception:
        return None


def _manual_wave_worker(parcel_ids):
    """Owner-triggered wave: track all given parcels right now.
    Does NOT touch the hourly schedule (seconds_to_next keeps ticking).
    Stops early if the hourly job is about to fire (<= 60 s) or if it has
    already started (MANUAL_WAVE['stop'] = True set by hourly_job)."""
    MANUAL_WAVE.update({"active": True, "stop": False, "total": len(parcel_ids),
                        "done": 0, "started_at": ts(), "finished_at": None})
    try:
        for pid in parcel_ids:
            if MANUAL_WAVE["stop"]:
                break
            left = _seconds_to_next_hourly()
            if left is not None and left <= 60:
                break
            row = Q("SELECT id,tracking_number,user_id FROM parcels WHERE id=? "
                    "AND COALESCE(paused_reason,'') NOT IN (?,?,?) AND user_id IS NOT NULL",
                    pid, EXPIRED, DELIVERED, "invalid", one=True)
            if not row:
                MANUAL_WAVE["done"] += 1
                continue
            try:
                X("UPDATE parcels SET paused=0, paused_reason=NULL WHERE id=?", pid)
                start_tracking(pid, row["tracking_number"], row["user_id"], headless=True)
            except Exception:
                app.logger.exception("manual wave failed for parcel %s", pid)
            MANUAL_WAVE["done"] += 1
            time.sleep(0.5)
    finally:
        MANUAL_WAVE["active"] = False
        MANUAL_WAVE["finished_at"] = ts()


HOURLY_STATE = {"last_run": None, "last_count": 0}


def _refresh_hourly_state_from_db():
    """Load last hourly run timestamp + count from the logs table."""
    try:
        r = Q("SELECT timestamp, message FROM logs WHERE step='hourly' ORDER BY id DESC LIMIT 1", one=True)
        if r:
            HOURLY_STATE["last_run"] = r["timestamp"]
            m = re.search(r"(\d+)", r["message"] or "")
            HOURLY_STATE["last_count"] = int(m.group(1)) if m else 0
    except Exception:
        pass


def _schedule_payload():
    """Global hourly schedule state, safe to call any time."""
    job = None
    if scheduler.running:
        try:
            job = scheduler.get_job("hourly")
        except Exception:
            job = None
    next_run_iso = None
    seconds_to_next = None
    if job:
        nrt = getattr(job, "next_run_time", None)
        if nrt is not None:
            try:
                next_run_iso = nrt.isoformat()
                seconds_to_next = max(0, int((nrt - datetime.now(TZ)).total_seconds()))
            except Exception:
                pass
    last_run_iso = HOURLY_STATE.get("last_run")
    seconds_since_last = None
    if last_run_iso:
        try:
            lr = datetime.fromisoformat(last_run_iso)
            if lr.tzinfo is None:
                lr = lr.replace(tzinfo=TZ)
            seconds_since_last = max(0, int((datetime.now(TZ) - lr).total_seconds()))
        except Exception:
            pass
    return {
        "enabled": bool(job) and not HOURLY_DISABLED,
        "last_run": last_run_iso,
        "last_count": HOURLY_STATE.get("last_count", 0),
        "next_run": next_run_iso,
        "seconds_to_next": seconds_to_next,
        "seconds_since_last": seconds_since_last,
        "now": ts(),
    }


def hourly_job():
    """Runs at minute 0 of every hour: 00:00, 01:00, ..., 23:00 (24x/day).
    Retries every parcel that isn't in a terminal state (delivered / expired),
    INCLUDING parcels that failed on previous runs (paused=1, paused_reason=<error>).
    Manual retry (the '🔄 رهگیری مجدد' button) is unaffected and can be
    pressed at any time."""
    HOURLY_STATE["last_run"] = ts()
    prune_solved()
    rows = Q("SELECT id,tracking_number,user_id FROM parcels "
             "WHERE COALESCE(paused_reason,'') NOT IN (?,?,?) AND user_id IS NOT NULL",
             EXPIRED, DELIVERED, "invalid")
    HOURLY_STATE["last_count"] = len(rows)
    try:
        X("INSERT INTO logs(user_id,parcel_id,timestamp,step,message) VALUES(?,?,?,?,?)",
          None, None, ts(), "hourly", f"رهگیری ساعتی: {len(rows)} مرسوله")
    except Exception:
        pass
    if not rows:
        return
    for r in rows:
        try:
            X("UPDATE parcels SET paused=0, paused_reason=NULL WHERE id=?", r["id"])
            start_tracking(r["id"], r["tracking_number"], r["user_id"], headless=True)
            time.sleep(0.5)
        except Exception:
            app.logger.exception("hourly_job failed for parcel %s", r["id"])





















app.jinja_env.globals["BADGE"] = BADGE


