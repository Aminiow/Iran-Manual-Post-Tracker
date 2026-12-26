# Bot (Telethon)

## Setup
1. Get API_ID and API_HASH at my.telegram.org and a token from @BotFather.
2. Set on the site: BOT_USERNAME, BOT_SECRET.
3. Set for the bot: API_ID, API_HASH, BOT_TOKEN, BOT_SECRET (same value), SITE_URL (for example http://127.0.0.1:5000).
4. `pip install telethon requests`, then `python bot/bot.py`

## Link an account
On the site open /telegram, create a code, and press the button or have it emailed.

## Commands
/list, /add CODE, /show CODE, /remove CODE, /password NEW, /unlink, /help COMMAND

## Own bots and alerts
Users add their own token at /mybot; it accepts commands from them while bot.py runs. The owner gets signup and ban alerts once their Telegram is linked.

## Proxy
Set PROXY_URL=socks5://host:port (or http://), or TG_MTPROXY=host:port:secret. Needs `pip install "requests[socks]"`. Users' own bots use the same proxy.
