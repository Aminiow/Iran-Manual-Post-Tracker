@app.context_processor
def ctx():
    return {"user": current_user(), "v": VERSION}


@app.template_filter("render_log_msg")
def render_log_msg(m):
    return Markup(re.sub(
        r"\[debug/([A-Za-z0-9_.\-]+\.(?:html|bin|png|jpg|jpeg|gif|txt))\]",
        r'<a href="/debug/\1" target="_blank" class="dbg">[debug/\1]</a>',
        str(escape(m or ""))))


@app.errorhandler(400)
@app.errorhandler(401)
@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(409)
@app.errorhandler(422)
@app.errorhandler(429)
def http_error(e):
    msg = {
        400: "درخواست نامعتبر است.",
        401: "احراز هویت لازم است.",
        403: "دسترسی مجاز نیست.",
        404: "پیدا نشد.",
        409: "تداخل در وضعیت فعلی.",
        422: "داده‌های ورودی نامعتبر است.",
        429: "درخواست‌های بیش از حد — کمی بعد دوباره امتحان کنید.",
    }.get(e.code, "خطا")
    if request.path.startswith("/api/"):
        return jsonify(ok=False, error=msg, code=e.code), e.code
    return (redirect(url_for("login")) if e.code == 401
            else render_template("notfound", title=msg)), (302 if e.code == 401 else e.code)


@app.errorhandler(500)
def server_error_page(e):
    msg = "خطای داخلی سرور."
    if request.path.startswith("/api/"):
        return jsonify(ok=False, error=msg, code=500), 500
    return render_template("notfound", title=msg), 500


