import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "bot"))
import bot

def test_parse():
    assert bot.parse("/start abc") == ("link", "abc")
    assert bot.parse("/add@my_bot 123") == ("add", "123")
    assert bot.parse("hello") == ("help", "")

def test_replies(monkeypatch):
    monkeypatch.setattr(bot, "call", lambda *a: {"ok": True, "text": "t", "codes": ["111"]})
    assert "/add" in bot.reply("help", "add", 1)[0]
    assert "مثال" in bot.reply("show", "", 1)[0]
    assert bot.reply("list", "", 1)[1][0][0][1] == "show:111"
    assert bot.reply("ask", "111", 1)[1][0][0][1] == "remove:111"
