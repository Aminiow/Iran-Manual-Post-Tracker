import os
for k in ("SMTP_HOST", "PUBLIC_URL"):
    os.environ.pop(k, None)
os.environ["CSRF_OFF"] = "1"
os.environ.pop("PROXY_URL", None)
os.environ["CAPTCHA_OFF"] = "1"
os.environ["BOT_AUTORUN"] = "0"
