def save_events(pid, evs):
    """Insert/update events for a parcel.
    Returns (count_of_new, [new_event_ids]) so the caller can queue a
    notification containing exactly the events the user hasn't seen yet."""
    n, st, new_ids = 0, ts(), []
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
                new_id = c.execute(
                    "INSERT INTO events(parcel_id,date_str,time_str,seq,description,location,first_seen) VALUES(?,?,?,?,?,?,?)",
                    (pid, e["date"], e["time"], e["seq"], e["description"], e["location"], st)).lastrowid
                old[k] = new_id
                new_ids.append(new_id)
                n += 1
    return n, new_ids


def fail_reason(steps):
    """Return the *message* of the first failing step (not the generic 'end')."""
    for s in steps:
        if s.get("step") in ("invalid", "expired", "timeout", "captcha_wrong", "error"):
            return s.get("msg") or s["step"]
    return "tracking failed"


def run_tracking(pid, number, headless=False):
    started, ok, err, n = ts(), 0, None, 0
    try:
        emit(pid, "start", "فرآیند رهگیری آغاز شد.")
        res = track_parcel(pid, number, headless=headless)
        fin = ts()
        if res:
            n, new_ids = save_events(pid, res["events"])
            ok, d = 1, res["delivered"]
            X("UPDATE parcels SET last_checked=?,last_success=?,last_error=NULL,paused=?,paused_reason=?,delivered=?,"
              "delivered_at=COALESCE(?,delivered_at),courier_name=? WHERE id=?",
              fin, fin, int(d), DELIVERED if d else None, int(d),
              fin if d else None, res["courier_name"], pid)

            if n > 0 and new_ids:
                try:
                    owner_uid = OWNER.get(pid) or Q(
                        "SELECT user_id FROM parcels WHERE id=?", pid, one=True)[0]
                    X("INSERT INTO notifications(user_id,parcel_id,event_ids,created_at) VALUES(?,?,?,?)",
                      owner_uid, pid, json.dumps(new_ids), ts())
                except Exception:
                    app.logger.exception("queue notification failed for parcel %s", pid)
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


def start_tracking(pid, number, uid, headless=False):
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
    threading.Thread(target=run_tracking, args=(pid, number, headless),
                     daemon=True, name=f"parcel-{pid}").start()
    return True


