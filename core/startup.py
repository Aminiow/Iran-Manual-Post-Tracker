def bootstrap():
    init_db()
    _refresh_hourly_state_from_db()

    cut = time.time() - CAPTCHA_TIMEOUT
    for f in CAPTCHA_DIR.glob("captcha_*"):
        try:
            if f.is_file() and f.stat().st_mtime < cut:
                f.unlink(missing_ok=True)
        except OSError:
            pass
    prune_solved()
    with LOCK:
        for _pid in list(RUNS):
            if not RUNS[_pid].running:
                RUNS.pop(_pid, None)
    if not scheduler.running and not HOURLY_DISABLED:
        scheduler.add_job(
            hourly_job,
            CronTrigger(minute=0, hour="*", timezone=TZ),
            id="hourly", max_instances=1, coalesce=True, misfire_grace_time=300,
            replace_existing=True,
        )
        scheduler.start()
        atexit.register(lambda: scheduler.running and scheduler.shutdown(wait=False))
    print(f"Iran-Post-Tracker v{VERSION} : http://{HOST}:{PORT}  |  db={DB_PATH}"
          + ("  |  auto-captcha=ON" if AUTO_CAPTCHA else "  |  auto-captcha=OFF")
          + ("  |  hourly=OFF" if HOURLY_DISABLED else ""))


