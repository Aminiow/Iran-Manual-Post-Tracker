SW_JS = r"""
self.addEventListener('install', e => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('notificationclick', e => {
  e.notification.close();
  const url = (e.notification.data && e.notification.data.url) || '/';
  e.waitUntil((async () => {
    const all = await self.clients.matchAll({type:'window', includeUncontrolled:true});
    const match = all.find(c => c.url.endsWith(url));
    if (match) return match.focus();
    return self.clients.openWindow(url);
  })());
});
self.addEventListener('message', e => {
  const d = e.data || {};
  if (d.type === 'notify') {
    const tag = d.tag || ('sw-notif-' + Date.now());
    self.registration.showNotification(d.title || 'رهگیری مرسولات پستی', {
      body: d.body || '',
      icon: d.icon || ("data:image/svg+xml;utf8," + encodeURIComponent(
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'><rect width='64' height='64' rx='12' fill='%2308317d'/><text x='50%25' y='55%25' text-anchor='middle' font-size='36'>📮</text></svg>")),
      tag: tag,
      data: { url: d.url || '/' },
      renotify: d.renotify ? true : false,
    });
  }
});
"""


@app.get("/sw.js")
def service_worker():
    r = app.response_class(SW_JS, mimetype="application/javascript")
    r.headers["Service-Worker-Allowed"] = "/"
    r.headers["Cache-Control"] = "no-cache, no-store, max-age=0"
    r.headers["Pragma"] = "no-cache"
    return r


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
        r = Q("SELECT id,password_hash,active FROM users WHERE ?1 IN (username,email,phone)",
              request.form.get("username", "").strip().lower(), one=True)
        if r and r["active"] and check_password_hash(r["password_hash"], request.form.get("password", "")):
            session.update(uid=r["id"])
            session.permanent = True
            X("UPDATE users SET last_login=? WHERE id=?", ts(), r["id"])
            nxt = request.args.get("next", "")
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("index"))
        err = "نام کاربری یا رمز عبور اشتباه است."
    return render_template("login", error=err, forgot=False, reset=False, reset_ok=False,
                           reset_info=None, reset_link=None)


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))

@app.post("/logout")
def logout_post_alias():
    return logout()


@app.route("/forgot", methods=["GET", "POST"])
def forgot_password():
    err, link, info = None, None, None
    if request.method == "POST":
        un = (request.form.get("username") or "").strip().lower()
        ct = (request.form.get("contact") or "").strip()
        u = Q("SELECT id,contact FROM users WHERE username=? AND active=1", un, one=True)
        if not u or (u["contact"] or "").strip().lower() != ct.lower():
            err = "نام کاربری و ایمیل/تلفن مطابقت ندارند."
        else:
            tok = secrets.token_urlsafe(24)
            exp = (datetime.now(TZ) + timedelta(minutes=15)).isoformat(timespec="seconds")
            X("INSERT INTO reset_tokens(user_id,token_hash,expires_at) VALUES(?,?,?)",
              u["id"], sha(tok), exp)
            link = url_for("reset_password", token=tok, _external=True)
            info = "لینک بازیابی ساخته شد (اعتبار: ۱۵ دقیقه). آن را از مدیر سامانه بگیرید."
            print(f"[forgot-password] reset link for {un}: {link}")
    return render_template("login", error=err, forgot=True, reset_link=None, reset_info=info)


@app.route("/reset/<token>", methods=["GET", "POST"])
def reset_password(token):
    h = sha(token)
    r = Q("SELECT * FROM reset_tokens WHERE token_hash=? AND used=0", h, one=True)
    err, ok = None, False
    if not r:
        err = "لینک بازیابی نامعتبر یا منقضی است."
    else:
        try:
            exp = datetime.fromisoformat(r["expires_at"])
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=TZ)
            if datetime.now(TZ) > exp:
                err = "لینک بازیابی منقضی شده است."
        except Exception:
            err = "لینک بازیابی نامعتبر است."
    if not err and request.method == "POST":
        pw = request.form.get("password", "")
        pw2 = request.form.get("password2", "")
        if len(pw) < 8:
            err = "رمز عبور باید حداقل ۸ کاراکتر باشد."
        elif pw != pw2:
            err = "رمزها یکسان نیستند."
        else:
            X("UPDATE users SET password_hash=? WHERE id=?",
              generate_password_hash(pw, method="pbkdf2:sha256:600000"), r["user_id"])
            X("UPDATE reset_tokens SET used=1 WHERE id=?", r["id"])
            ok = True
    return render_template("login", error=err, reset=True, reset_ok=ok)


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


