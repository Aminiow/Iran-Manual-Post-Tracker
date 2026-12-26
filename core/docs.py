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


