txt = lambda el: re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()


def has_results(s):
    return bool(s.select_one("#listView .event-item, #trackingResults .event-item"))


def parse_results(html):
    soup = BeautifulSoup(html, "html.parser") if isinstance(html, str) else html
    root = soup.find(id="listView") or soup.find(id="trackingResults")
    items = root.select(".event-item") if root else []
    evs = []
    for i, item in enumerate(items):
        title = item.select_one(".event-title")
        if not title:
            continue
        man = title.select_one(".show-postman")
        name = man.get("data-fullname") if man else None
        for b in title.find_all(["button", "a"]):
            b.decompose()
        when, where = "", ""
        for sp in item.select(".event-meta span"):
            if sp.select_one(".fa-clock"):
                when = txt(sp)
            elif sp.select_one(".fa-location-dot"):
                where = txt(sp)
        date, _, clock = when.rpartition(" - ")
        evs.append({"date": date or when, "time": clock if date else "",
                    "seq": str(len(items) - i), "description": txt(title),
                    "location": where, "courier_name": name})
    return {"events": evs}


def build_form(soup, number, code):
    data = {el["name"]: el.get("value", "") for el in soup.select("#searchForm input[name]")}
    data.update(ParcelCode=number, Captcha=code)
    return data


def server_error(soup):
    for sel in (".alert-danger", ".text-danger", ".field-validation-error",
                ".validation-summary-errors", "#lblError", "#lblMessage",
                "#resultsHost .alert", "#resultsHost .text-danger"):
        for n in soup.select(sel):
            if 3 < len(t := txt(n)) < 500:
                return t
    host = soup.find(id="resultsHost")
    if host:
        for t in re.findall(r"[\u0600-\u06FF][^<>]{6,300}", host.get_text(" ", strip=True)):
            if any(k in t for k in ("کد", "اشتباه", "نامعتبر", "خطا", "مجدد", "امنیتی")):
                return t.strip()
    return None


def solve_captcha_svg(svg_bytes):
    """Extract the 4 digits from Iran Post's SVG captcha.
    Rejects all-same-digit results (e.g. '0000') and text inside invisible
    / metadata nodes. Returns '' on anything suspicious so the caller falls
    back to manual input instead of submitting a guaranteed-wrong code.
    """
    try:
        txt_ = svg_bytes.decode("utf-8", errors="replace")
        soup = BeautifulSoup(txt_, "html.parser")
        invisible = {"defs", "clippath", "mask", "symbol", "title", "desc", "metadata"}
        digits = []
        for t in soup.find_all("text"):
            par = t.parent
            skip = False
            while par is not None and getattr(par, "name", None):
                name = (par.name or "").lower()
                if name in invisible:
                    skip = True
                    break
                for attr in ("opacity", "fill-opacity", "stroke-opacity"):
                    v = par.get(attr)
                    if v not in (None, "", "1", "1.0"):
                        try:
                            if float(v) == 0.0:
                                skip = True
                                break
                        except ValueError:
                            pass
                if not skip:
                    for attr in ("display", "visibility"):
                        if (par.get(attr) or "").lower() in ("none", "hidden"):
                            skip = True
                            break
                if skip or (par.get("aria-hidden") or "").lower() == "true":
                    skip = True
                    break
                par = par.parent
            if skip:
                continue

            if (t.get("opacity") or "") == "0" or (t.get("display") or "").lower() == "none":
                continue
            s = (t.get_text() or "").strip()
            if not s:
                continue
            for ch in s:
                if ch.isdigit():
                    digits.append(ch)
        if len(digits) != 4:
            return ""
        code = "".join(digits)
        if code == "0000" or len(set(code)) == 1:
            return ""
        return code
    except Exception:
        return ""


INVALID_PAT = ("نامعتبر", "یافت نشد", "وجود ندارد", "اشتباه است",
               "مرسوله ای با این مشخصات", "مرسوله‌ای با این مشخصات")
EXPIRED_PAT = ("شش ماه",)
WRONG_CAP_PAT = ("کد امنیتی", "کپچا", "امنیتی")


def classify_rejection(soup):
    """Inspect a POST response body and decide what kind of rejection it is.
    Returns one of: 'invalid' | 'expired' | 'wrong_captcha' | None."""
    try:
        text = (soup.find(id="resultsHost") or soup).get_text(" ", strip=True)
    except Exception:
        text = ""
    if any(p in text for p in EXPIRED_PAT) or re.search(r"\b1002\b", text):
        return "expired"
    if any(p in text for p in INVALID_PAT):
        return "invalid"
    err = server_error(soup) or ""
    if any(k in err for k in WRONG_CAP_PAT):
        return "wrong_captcha"
    return None


def _extract_captcha(soup):
    """Return (img_src, form_soup) or (None, None) if not found."""
    pic = soup.find(id="captchaImage")
    form = soup.find(id="searchForm")
    if pic and pic.get("src") and form:
        return pic["src"], form
    return None, None


def _fetch_captcha_bytes(s, base_url, soup, number, pid):
    """Fetch captcha image bytes using the form's img src on the current soup.
    Returns (bytes, ctype, cap_url) or (None, None, None) on failure."""
    src, form = _extract_captcha(soup)
    if not src:
        return None, None, None
    cap_url = urljoin(base_url, src)
    cap_headers = {
        "Referer": base_url,
        "Accept": "image/avif,image/webp,image/png,image/svg+xml,image/*,*/*;q=0.8",
        "X-Requested-With": "XMLHttpRequest",
        "Sec-Fetch-Dest": "image",
        "Sec-Fetch-Mode": "no-cors",
        "Sec-Fetch-Site": "same-origin",
    }
    try:
        cr = fetch(s, cap_url, headers=cap_headers)
    except requests.RequestException as e:
        emit(pid, "error", f"خطا در دریافت تصویر کپچا: {e}  [url={cap_url[:120]}]")
        return None, None, None
    return cr.content, (cr.headers.get("Content-Type") or "").lower(), cap_url


def _submit_captcha_code(s, url, form_soup, number, code, pid):
    """POST the solved code; return (success, response_soup_or_None).
    4xx responses are NOT transport errors — Iran Post returns 400 with a
    usable HTML body carrying "شماره مرسوله نامعتبر است" etc. Only 5xx or
    an empty body is a real failure."""
    try:
        post = s.post(SEARCH_URL, data=build_form(form_soup, number, code), timeout=TIMEOUT,
                      headers={"Referer": url, "Origin": SITE})
    except requests.RequestException as e:
        emit(pid, "error", f"خطا در ارتباط با سرور پست: {e}")
        return False, None
    if post.status_code >= 500 or not (post.text or "").strip():
        emit(pid, "error", f"پاسخ نامعتبر از سرور پست (HTTP {post.status_code})")
        return False, None
    return True, BeautifulSoup(post.text, "html.parser")


def dump_html(number, label, html):
    name = f"{label}_{number[-6:]}_{int(time.time())}.html"
    try:
        (DEBUG_DIR / name).write_text(html, encoding="utf-8")
        for o in sorted(DEBUG_DIR.glob("*.html"), key=lambda p: p.stat().st_mtime)[:-DEBUG_KEEP]:
            o.unlink(missing_ok=True)
    except OSError:
        pass
    return name


def prune_solved():
    cut = time.time() - SOLVED_DAYS * 86400
    for f in SOLVED_DIR.glob("*"):
        try:
            f.stat().st_mtime < cut and f.unlink(missing_ok=True)
        except OSError:
            pass
    try:
        X("DELETE FROM notifications WHERE delivered=1 AND delivered_at IS NOT NULL "
          "AND delivered_at < ?",
          (datetime.now(TZ) - timedelta(days=30)).isoformat(timespec="seconds"))
    except Exception:
        pass


def fetch(s, url, **k):
    r = s.get(url, timeout=TIMEOUT, **k)
    r.raise_for_status()
    return r


def settle(path, code):
    try:
        if code and path.exists():
            path.replace(SOLVED_DIR / f"{path.stem}_{code}{path.suffix}")
        else:
            path.unlink(missing_ok=True)
    except OSError:
        pass


def finalize(pid, html_or_soup):
    evs = parse_results(html_or_soup)["events"]
    dl, cn = False, None
    if evs:
        d = evs[0]["description"]
        dl, ofd = match(d, DONE_PAT), match(d, OUT_PAT)
        if dl or ofd:
            cn = evs[0]["courier_name"]
            who = f" — نامه‌رسان: {cn}" if cn else ""
            emit(pid, "delivered" if dl else "out_for_delivery",
                 ("مرسوله تحویل گیرنده شده است" if dl else "مرسوله در دست نامه‌رسان است") + who)
    return {"events": evs, "delivered": dl, "courier_name": cn}


MAX_CAPTCHA_ATTEMPTS = 3


def _classify_captcha(body, ctype):
    head = body[:8]
    stripped = body.lstrip()
    is_png = head.startswith(b"\x89PNG\r\n\x1a\n")
    is_jpg = head.startswith(b"\xff\xd8\xff")
    is_gif = head.startswith((b"GIF87a", b"GIF89a"))
    is_svg = (b"<svg" in body[:200].lower()) or ("svg" in ctype) or stripped.startswith(b"<?xml")
    is_img = is_png or is_jpg or is_gif or is_svg or ctype.startswith("image/")
    if len(body) < 50 or not is_img:
        return None
    return ".svg" if is_svg else ".png" if is_png else ".jpg" if is_jpg else ".gif" if is_gif else ".png"


def track_parcel(pid, number, headless=False):
    s = requests.Session()
    s.headers.update(HEADERS)
    url = TRACK_URL.format(number)
    emit(pid, "loading", "در حال بارگذاری صفحه رهگیری...")
    try:
        r = fetch(s, url)
    except requests.RequestException as e:
        return emit(pid, "error", f"خطا در دریافت صفحه رهگیری: {e}")
    soup = BeautifulSoup(r.text, "html.parser")
    if has_results(soup):
        emit(pid, "loaded", "نتایج مستقیماً از صفحه دریافت شد")
        return finalize(pid, r.text)

    last_err = None
    for attempt in range(1, MAX_CAPTCHA_ATTEMPTS + 1):
        emit(pid, "captcha", f"در حال دریافت تصویر کد امنیتی (تلاش {attempt}/{MAX_CAPTCHA_ATTEMPTS})...")
        src, form = _extract_captcha(soup)
        if not src:
            return emit(pid, "error",
                        f"فرم یا تصویر کپچا در صفحه پیدا نشد. [debug/{dump_html(number, 'page', r.text)}]")

        cap_url = urljoin(r.url, src)
        sep = "&" if "?" in cap_url else "?"
        cap_url = f"{cap_url}{sep}t={int(time.time() * 1000)}"
        cap_headers = {
            "Referer": r.url,
            "Accept": "image/avif,image/webp,image/png,image/svg+xml,image/*,*/*;q=0.8",
            "X-Requested-With": "XMLHttpRequest",
            "Sec-Fetch-Dest": "image",
            "Sec-Fetch-Mode": "no-cors",
            "Sec-Fetch-Site": "same-origin",
        }
        try:
            cr = fetch(s, cap_url, headers=cap_headers)
        except requests.RequestException as e:
            return emit(pid, "error", f"خطا در دریافت تصویر کپچا: {e}  [url={cap_url[:120]}]")

        body, ctype = cr.content, (cr.headers.get("Content-Type") or "").lower()
        ext = _classify_captcha(body, ctype)
        if ext is None:
            head = body[:8]
            ts_tag = int(time.time() * 1000)
            bad_name = f"captcha_bad_{number[-6:]}_{ts_tag}.bin"
            try:
                (DEBUG_DIR / bad_name).write_bytes(body[:200_000])
            except OSError:
                pass
            preview = ""
            try:
                preview = re.sub(r"\s+", " ", body.decode("utf-8", errors="replace")[:400]).strip()
            except Exception:
                preview = repr(head)
            persian_err = ""
            for kw in ("کد", "امنیتی", "منقضی", "غیرمجاز", "خطا", "دسترسی", "کپچا", "تکرار", "زیاد"):
                if kw in preview:
                    persian_err = preview[:300]
                    break
            msg = (f"پاسخ سرور برای تصویر کپچا معتبر نیست "
                   f"[status={cr.status_code} ctype={ctype or '-'} len={len(body)} first={head!r}]")
            if persian_err:
                msg += f" — سرور: {persian_err}"
            msg += f" [debug/{bad_name}]"
            return emit(pid, "error", msg)

        fn = f"captcha_{pid}_{int(time.time() * 1000)}{ext}"
        path = CAPTCHA_DIR / fn
        try:
            path.write_bytes(body)
        except OSError as e:
            return emit(pid, "error", f"خطا در ذخیره تصویر کپچا: {e}")


        if AUTO_CAPTCHA and ext == ".svg":
            auto_code = solve_captcha_svg(body)
            if auto_code:
                emit(pid, "submit", f"کد امنیتی به‌صورت خودکار خوانده شد ({auto_code})؛ در حال ارسال...")
                ok_post, rs = _submit_captcha_code(s, url, soup, number, auto_code, pid)
                if ok_post and rs is not None:
                    if has_results(rs):
                        settle(path, auto_code)
                        emit(pid, "loaded", "رهگیری با موفقیت انجام شد (کپچا خودکار).")
                        return finalize(pid, rs)
                    kind = classify_rejection(rs)
                    if kind == "invalid":
                        settle(path, None)
                        return emit(pid, "invalid",
                                    "شماره مرسوله نامعتبر است یا در سامانه پست یافت نشد.")
                    if kind == "expired":
                        settle(path, None)
                        return emit(pid, "expired", "اطلاعات این مرسوله به دلیل گذشت بیش از شش ماه در دسترس نیست.")
                    err_txt = server_error(rs)
                    last_err = err_txt or "کد خودکار پذیرفته نشد"
                    emit(pid, "captcha_wrong",
                         f"کد خودکار رد شد ({err_txt or 'بدون پیام'})؛ تلاش مجدد...",
                         {"orig": fn, "attempt": attempt, "wrong": True})

                    soup = rs
                    settle(path, None)
                    if attempt < MAX_CAPTCHA_ATTEMPTS:
                        time.sleep(0.7)
                        continue

                    if headless:
                        return emit(pid, "captcha_wrong",
                                    f"کپچای خودکار در {MAX_CAPTCHA_ATTEMPTS} تلاش ناموفق بود: {last_err}")


        if headless:
            settle(path, None)
            return emit(pid, "captcha_wrong",
                        "کپچای خودکار خوانده نشد (headless؛ بدون انتظار دستی).")

        solved = None
        ev = threading.Event()
        try:
            with LOCK:
                CAP_EV[pid] = ev
                CAP_CODE.pop(pid, None)
            emit(pid, "waiting_captcha",
                 f"لطفاً کد امنیتی تصویر را وارد کنید (تلاش {attempt}/{MAX_CAPTCHA_ATTEMPTS}).",
                 {"orig": fn, "timeout": CAPTCHA_TIMEOUT,
                  "expires": (datetime.now(TZ) + timedelta(seconds=CAPTCHA_TIMEOUT)).isoformat(),
                  "attempt": attempt})
            ok = ev.wait(CAPTCHA_TIMEOUT)
            with LOCK:
                code = CAP_CODE.pop(pid, None)
                CAP_EV.pop(pid, None)
            if not ok or not code:
                return emit(pid, "timeout",
                            "مهلت وارد کردن کد امنیتی به پایان رسید." if not ok else "کد امنیتی دریافت نشد.")
            emit(pid, "submit", "کد امنیتی دریافت شد؛ در حال ارسال به سرور پست...")
            ok_post, rs = _submit_captcha_code(s, url, soup, number, code, pid)
            if not ok_post or rs is None:
                return
            if has_results(rs):
                solved = code
                emit(pid, "loaded", "رهگیری با موفقیت انجام شد.")
                return finalize(pid, rs)
            kind = classify_rejection(rs)
            if kind == "invalid":
                return emit(pid, "invalid",
                            "شماره مرسوله نامعتبر است یا در سامانه پست یافت نشد.")
            if kind == "expired":
                return emit(pid, "expired", "اطلاعات این مرسوله به دلیل گذشت بیش از شش ماه در دسترس نیست.")
            err = server_error(rs)
            emit(pid, "captcha_wrong",
                 (f"خطای سرور: {err}" if err else "کد اشتباه است.")
                 + f" [debug/{dump_html(number, 'no_result', str(rs))}]",
                 {"orig": fn, "attempt": attempt, "wrong": True})
            soup = rs
            if attempt < MAX_CAPTCHA_ATTEMPTS:
                time.sleep(0.5)
                continue
            return
        finally:
            settle(path, solved)
    emit(pid, "captcha_wrong", f"کپچا در {MAX_CAPTCHA_ATTEMPTS} تلاش ناموفق ماند: {last_err or 'نامشخص'}")


