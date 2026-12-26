"""Telethon site bot, plus command support for users' own bots.
Env: API_ID API_HASH BOT_TOKEN BOT_SECRET SITE_URL"""
import asyncio, logging, os, time
from logging.handlers import RotatingFileHandler
from urllib.parse import parse_qs, urlparse
import requests
import sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from modules import envfile
envfile.load()

HELP = {"list": "/list — فهرست کدهای شما", "add": "/add کد — افزودن کد ۱۳ تا ۲۴ رقمی و رهگیری",
        "show": "/show کد — رویدادهای یک مرسوله", "remove": "/remove کد — حذف مرسوله",
        "password": "/password رمزجدید — تغییر رمز سایت (پیام پاک می‌شود)",
        "unlink": "/unlink — جدا کردن حساب از ربات", "help": "/help دستور — راهنمای هر دستور"}
EXAMPLE = "12345678901234567890"

def proxy_args(url):
    """Telethon connection arguments for socks5, socks4, http, mtproto and tg://proxy links."""
    if not url:
        return {}
    u = urlparse(url)
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    if "secret" in q:
        from telethon import connection
        return {"connection": connection.ConnectionTcpMTProxyRandomizedIntermediate,
                "proxy": (q.get("server") or u.hostname, int(q.get("port") or u.port), q["secret"])}
    return {"proxy": (u.scheme, u.hostname, u.port, True, u.username, u.password)}

def parse(text):
    head, _, arg = (text or "").strip().partition(" ")
    cmd = head.lstrip("/").split("@")[0].lower() if head.startswith("/") else ""
    if cmd == "start" and arg:
        return "link", arg.strip()
    return (cmd if cmd in HELP else "help"), arg.strip()

def call(action, tg_id, arg="", uid=None):
    try:
        direct = requests.Session()
        direct.trust_env = False  # the site is reached without any proxy
        r = direct.post(f"{os.environ['SITE_URL']}/api/bot/{action}", json={"tg_id": tg_id, "arg": arg, "uid": uid},
                          headers={"X-Bot-Secret": os.environ["BOT_SECRET"]}, timeout=20)
        r.raise_for_status()
        return r.json()
    except (requests.RequestException, ValueError):
        return {"ok": False, "text": "ارتباط با سایت برقرار نشد."}

MENU = [[("📦 فهرست کدها", "list:"), ("❓ راهنما", "help:")]]

def reply(action, arg, tg_id, uid=None):
    """Returns (text, rows of (label, data))."""
    if action == "help":
        return HELP.get(arg.lstrip("/"), "راهنما\n" + "\n".join(HELP.values())), MENU
    if action == "ask":
        return f"حذف {arg}؟", [[("بله، حذف شود", "remove:" + arg), ("خیر", "list:")]]
    if action in ("add", "show", "remove") and not arg:
        return f"{HELP[action]}\nمثال: /{action} {EXAMPLE}", MENU
    res = call(action, tg_id, arg, uid)
    rows = [[("🔎 " + c, "show:" + c), ("🗑", "ask:" + c)] for c in res.get("codes", [])[:20]]
    return res["text"][:4000], rows + MENU

def setup_logs():
    os.makedirs("logs", exist_ok=True)
    level = os.environ.get("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(level=100 if level == "NONE" else level, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[logging.StreamHandler(), RotatingFileHandler("logs/bot.log", maxBytes=1_000_000, backupCount=3)])
    logging.Formatter.converter = time.gmtime

async def start_bot(token, name, uid=None, chat=None, net=None):
    from telethon import TelegramClient, events, Button
    bot = await TelegramClient(name, int(os.environ["API_ID"]), os.environ["API_HASH"], **(net or {})).start(bot_token=token)
    buttons = lambda rows: [[Button.inline(t, d.encode()) for t, d in row] for row in rows]

    async def allowed(e):
        if uid is None:
            return True
        if chat.startswith("@"):
            sender = await e.get_sender()
            if (sender.username or "").lower() != chat[1:].lower():
                return False
            await asyncio.to_thread(call, "claim", e.sender_id, sender.username, uid)
            return True
        return str(e.sender_id) == chat

    @bot.on(events.NewMessage(incoming=True, func=lambda e: e.is_private))
    async def on_message(e):
        if not await allowed(e):
            return
        action, arg = parse(e.raw_text)
        logging.info("command %s from %s", action, e.sender_id)
        if action == "password" and arg:
            await e.delete()
        text, rows = await asyncio.to_thread(reply, action, arg, e.sender_id, uid)
        await e.respond(text, buttons=buttons(rows))

    @bot.on(events.CallbackQuery)
    async def on_button(e):
        await e.answer()
        if await allowed(e):
            action, _, arg = e.data.decode().partition(":")
            text, rows = await asyncio.to_thread(reply, action, arg, e.sender_id, uid)
            await e.respond(text, buttons=buttons(rows))
    return bot

def ctl(action, **data):
    try:
        direct = requests.Session()
        direct.trust_env = False
        r = direct.post(f"{os.environ['SITE_URL']}/api/botctl/{action}", json=data,
                        headers={"X-Bot-Secret": os.environ["BOT_SECRET"]}, timeout=20)
        r.raise_for_status()
        return r.json()
    except (requests.RequestException, ValueError):
        return {"ok": False}

async def report(**data):
    await asyncio.to_thread(ctl, "report", **data)

async def ping(url):
    """Milliseconds to open a Telegram connection through the proxy, or -1."""
    from telethon import TelegramClient
    from telethon.sessions import MemorySession
    client = None
    try:
        client = TelegramClient(MemorySession(), int(os.environ["API_ID"]), os.environ["API_HASH"],
                                connection_retries=1, **proxy_args(url))
        start = time.monotonic()
        await asyncio.wait_for(client.connect(), 8)
        return int((time.monotonic() - start) * 1000) if client.is_connected() else -1
    except Exception:
        return -1
    finally:
        if client:
            try:
                await client.disconnect()
            except Exception:
                pass

async def ping_all(rows):
    result = {r["id"]: await ping(r["url"]) for r in rows}
    await report(pings=result)
    return result

async def serve(row, rows):
    """Runs the bots on one connection. Returns when another should be chosen."""
    token, net = os.environ["BOT_TOKEN"], proxy_args(row["url"])
    main_bot = await asyncio.wait_for(start_bot(token, "bot_" + token.split(":")[0], net=net), 40)
    own, tick = {}, 0
    try:
        me = await main_bot.get_me()
        await report(username=me.username, active=row["id"], status=f"متصل: @{me.username}")
        while main_bot.is_connected():
            cfg = await asyncio.to_thread(ctl, "config")
            if cfg["ok"]:
                now = cfg["proxies"]
                if [(r["id"], r["url"]) for r in now] != [(r["id"], r["url"]) for r in rows]:
                    return
                await ping_all([r for r in now if r["want"]])
            if tick % 6 == 0:
                if row["url"]:
                    ms = await ping(row["url"])
                    await report(pings={row["id"]: ms})
                    if ms < 0 or ms > 1000:
                        others = await ping_all([r for r in rows if r["id"] != row["id"]])
                        if ms < 0 or any(0 <= v < ms for v in others.values()):
                            return
                res = await asyncio.to_thread(call, "bots", 0)
                if res["ok"]:
                    want = {i["uid"]: (i["token"], i["chat"]) for i in res["items"]}
                    for uid in [u for u in own if own[u][0] != want.get(u)]:
                        await own.pop(uid)[1].disconnect()
                    for uid, (tok, chat) in want.items():
                        if uid not in own:
                            try:
                                own[uid] = ((tok, chat), await start_bot(tok, f"own_{uid}_{tok.split(':')[0]}", uid, chat, net))
                            except Exception as err:
                                logging.error("own bot failed for user %s %s", uid, type(err).__name__)
                for item in (await asyncio.to_thread(call, "events", 0)).get("items", []):
                    try:
                        await main_bot.send_message(item["tg_id"], item["text"])
                        sent = "1"
                    except Exception as err:
                        logging.warning("send failed: %s", type(err).__name__)
                        sent = "0"
                    if not item.get("alert"):
                        await asyncio.to_thread(call, "report", item["tg_id"], sent)
            tick += 1
            await asyncio.sleep(10)
    finally:
        for _, client in own.values():
            await client.disconnect()
        await main_bot.disconnect()

async def main():
    setup_logs()
    blocked = None
    while True:
        cfg = await asyncio.to_thread(ctl, "config")
        if not cfg["ok"] or cfg["sig"] == blocked:
            await asyncio.sleep(5)
            continue
        rows = cfg["proxies"]
        if rows:
            pings = await ping_all(rows)
            order = sorted((r for r in rows if pings[r["id"]] >= 0), key=lambda r: pings[r["id"]])
        else:
            order = [{"id": None, "url": os.environ.get("PROXY_URL", "")}]
        for row in order:
            try:
                await serve(row, rows)
                break
            except Exception as err:
                logging.error("bot failed: %s", type(err).__name__)
                await report(status=f"ناموفق: {type(err).__name__}", active=None)
        else:
            if rows:
                await report(status="هیچ پروکسی وصل نشد. پروکسی جدید اضافه کنید.", active=None)
                blocked = (await asyncio.to_thread(ctl, "config")).get("sig")
            else:
                await asyncio.sleep(30)

if __name__ == "__main__":
    asyncio.run(main())
