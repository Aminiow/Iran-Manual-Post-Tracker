"""One place that records every sent notification."""
def log(core, uid, title, body, reason, ok, failure):
    core.X("INSERT INTO notif_log(user_id,created_at,title,body,reason,ok,failure) VALUES(?,?,?,?,?,?,?)",
           uid, core.ts(), title, body, reason, int(ok), None if ok else failure)
