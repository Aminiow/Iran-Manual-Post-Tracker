"""Extra account details and clearing the notification history."""
from datetime import datetime
from flask import g, redirect, request

def register(core):
    app, Q = core.app, core.Q

    @app.context_processor
    def details():
        def info():
            uid = core.current_user()["id"]
            new_key = None
            if not Q("SELECT api_key_hash FROM users WHERE id=?", uid, one=True)[0]:
                new_key = core.rotate_key(uid)
            one = lambda sql: Q(sql, uid, one=True)
            guest = one("SELECT expires FROM guests WHERE user_id=?")
            left = guest and datetime.fromisoformat(guest[0]) - datetime.now(core.TZ)
            email = one("SELECT email FROM users WHERE id=?")[0]
            return dict(new_key=new_key, email=email, telegram=one("SELECT 1 FROM tg_links WHERE user_id=?"),
                        own=one("SELECT 1 FROM own_bots WHERE user_id=?"),
                        verified=one("SELECT 1 FROM confirms c JOIN users u ON u.id=c.user_id AND u.email=c.email WHERE c.done=1 AND u.id=?"),
                        warns=one("SELECT COUNT(*) FROM warnings WHERE user_id=?")[0],
                        left=left and f"{left.days} روز و {left.seconds // 3600} ساعت")
        return {"account_info": info}

    @app.post("/notifications/clear")
    @core.guard()
    def clear_history():
        core.X("DELETE FROM notif_log WHERE user_id=?1 AND (?2 IS NULL OR ok=?2)", g.u["id"], request.form.get("f", type=int))
        return redirect("/notifications")
