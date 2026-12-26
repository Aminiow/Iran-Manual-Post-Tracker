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


