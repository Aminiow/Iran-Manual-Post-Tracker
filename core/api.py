def api_error(code, message):
    """Uniform JSON error envelope. Returns (response, status)."""
    return jsonify(ok=False, error=message, code=code), code


API = dict(api=True)
bad = lambda m, c=400: (jsonify(ok=False, error=m), c)


@app.get("/api/parcels")
@guard(**API)
def api_list():
    return jsonify([dict(r) for r in Q("SELECT * FROM parcels WHERE user_id=? ORDER BY id DESC", g.u["id"])])


@app.post("/api/parcels")
@guard(**API)
def api_add():
    rate_limit(f"add:{g.u['id']}", 20, 60)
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
                if s.get("step") in ("invalid", "expired", "timeout", "captcha_wrong", "error"):
                    term_msg = s.get("msg") or s.get("step") or ""
                    break
        wrong = last.get("step") == "captcha_wrong"
        return {"running": st.running, "done": st.done, "steps": steps,
                "terminal": terminal(steps) if st.done else None,
                "latest_step": last.get("step", ""), "latest_msg": last.get("msg", ""),
                "terminal_msg": term_msg,
                "captcha_orig": data.get("orig") if (wc or wrong) else None,
                "captcha_expires": data.get("expires") if wc else None}


@app.get("/api/status/<int:pid>")
@guard(**API)
def api_status(pid):
    p = get_parcel(pid)
    s = _state_for_api(pid)
    s["last_error"] = p["last_error"] or ""
    return jsonify(s)


def _notif_payload(rows):
    out = []
    for r in rows:
        try:
            ids = json.loads(r["event_ids"] or "[]")
        except Exception:
            ids = []
        if not ids:
            continue
        qmarks = ",".join("?" * len(ids))
        evs = [dict(e) for e in Q(
            f"SELECT id,date_str,time_str,seq,description,location FROM events "
            f"WHERE id IN ({qmarks})", *ids)]
        evs.sort(key=lambda e: ((e.get("date_str") or ""), (e.get("time_str") or "")))
        pr = Q("SELECT label,tracking_number FROM parcels WHERE id=?", r["parcel_id"], one=True) or {}
        out.append({
            "id": r["id"], "parcel_id": r["parcel_id"],
            "label": pr.get("label") or "", "tracking_number": pr.get("tracking_number") or "",
            "events": evs,
        })
    return out


@app.get("/api/notifications/pending")
@guard(**API)
def api_notifications_pending():
    rows = Q("SELECT * FROM notifications WHERE user_id=? AND delivered=0 "
             "ORDER BY id LIMIT 100", g.u["id"])
    return jsonify(ok=True, items=_notif_payload(rows))


@app.post("/api/notifications/ack")
@guard(**API)
def api_notifications_ack():
    d = request.get_json(silent=True) or {}
    ids = d.get("ids") or []
    if not isinstance(ids, list) or not ids:
        return bad("ids لازم است.")
    clean = [int(i) for i in ids if str(i).isdigit()]
    if not clean:
        return bad("ids نامعتبر.")
    qmarks = ",".join("?" * len(clean))
    X(f"UPDATE notifications SET delivered=1, delivered_at=? "
      f"WHERE user_id=? AND delivered=0 AND id IN ({qmarks})",
      ts(), g.u["id"], *clean)
    return jsonify(ok=True, acked=len(clean))


@app.get("/api/schedule")
@guard(**API)
def api_schedule():
    """Global hourly schedule state: last run, next run, countdown."""
    return jsonify(_schedule_payload())


def owner_only():
    if g.u["role"] != "owner":
        abort(403)


@app.post("/api/owner/track_now")
@guard(**API)
def api_owner_track_now():
    owner_only()
    if MANUAL_WAVE["active"]:
        return api_error(409, "رّهگیری فوری هم‌اکنون در حال اجراست.")
    rows = Q("SELECT id FROM parcels WHERE COALESCE(paused_reason,'') NOT IN (?,?,?) "
             "AND user_id IS NOT NULL ORDER BY id", EXPIRED, DELIVERED, "invalid")
    ids = [r["id"] for r in rows]
    if not ids:
        return jsonify(ok=True, queued=0, message="مرسولهٔ قابل رهگیری وجود ندارد.")
    threading.Thread(target=_manual_wave_worker, args=(ids,), daemon=True,
                     name="manual-wave").start()
    return jsonify(ok=True, queued=len(ids),
                   message=f"رهگیری فوری برای {len(ids)} مرسوله آغاز شد.")


@app.get("/api/owner/wave_status")
@guard(**API)
def api_owner_wave_status():
    owner_only()
    return jsonify(
        ok=True,
        active=MANUAL_WAVE["active"],
        stop=MANUAL_WAVE["stop"],
        total=MANUAL_WAVE["total"],
        done=MANUAL_WAVE["done"],
        started_at=MANUAL_WAVE["started_at"],
        finished_at=MANUAL_WAVE["finished_at"],
        seconds_to_next=_seconds_to_next_hourly(),
    )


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
        steps = s.get("steps") or []
        out[str(pid)] = {"running": s["running"], "done": s["done"], "terminal": s["terminal"],
                         "latest_step": s["latest_step"], "latest_msg": s["latest_msg"],
                         "terminal_msg": s.get("terminal_msg", ""),
                         "last_error": errs.get(pid) or "",
                         "captcha_orig": s["captcha_orig"], "captcha_expires": s["captcha_expires"],
                         "step_count": len(steps),
                         "steps": steps[-3:]}
    return jsonify(out)


