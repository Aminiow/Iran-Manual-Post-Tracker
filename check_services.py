"""Tries the real mail server and Telegram with your settings: python check_services.py you@example.com"""
import os, sys
from email.message import EmailMessage
import requests
from modules import envfile, net
envfile.load()

E = os.environ
try:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = E.get("SMTP_FROM", E["SMTP_USER"]), sys.argv[1], "test"
    m.set_content("test")
    with net.SMTP(E["SMTP_HOST"], int(E.get("SMTP_PORT", "587")), timeout=20) as s:
        s.starttls()
        s.login(E["SMTP_USER"], E["SMTP_PASS"])
        s.send_message(m)
    print("Email: sent, check your inbox")
except Exception as e:
    print("Email: failed -", type(e).__name__, e)
try:
    r = requests.get(f"https://api.telegram.org/bot{E['BOT_TOKEN']}/getMe", timeout=15, proxies=net.proxies()).json()
    print("Telegram:", "OK @" + r["result"]["username"] if r.get("ok") else "token rejected")
except Exception as e:
    print("Telegram: failed -", type(e).__name__)  # message omitted: it would contain the token
