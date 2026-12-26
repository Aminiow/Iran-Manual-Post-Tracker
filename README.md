# Iran Post Tracker · رهگیر مرسوله پست ایران

Parcel tracking site plus a Telegram bot.
**وب‌سایت رهگیری مرسوله پست به‌همراه ربات تلگرام.**

[English](#english) · [فارسی](#فارسی)

---

<a name="english"></a>
# English

Iran Post Tracker is a self-hosted web app that tracks Iranian postal parcels
(tracking.post.ir) and mirrors the same data through a Telegram bot. It stores
everything in a **SQLCipher-encrypted** database and never falls back to
plaintext SQLite.

- Site setup and features: [README_SITE.md](README_SITE.md)
- Bot setup and commands: [bot/README.md](bot/README.md)

## Features

- Parcel tracking with a full status timeline and receipt view.
- Web UI: accounts, registration, per-user parcels, notifications, settings,
  proxy manager, and an admin panel.
- Telegram bot that mirrors tracking and notifications from the same backend.
- Automatic and manual (human-solved) CAPTCHA handling.
- Hourly / scheduled background checks.
- Expired and invalid tracking numbers are detected and treated as terminal.
- Proxy support with ping and failover.
- All data stays on your own server; the bot never opens the database directly.

## Quick start (Termux)

Install the app dependencies and the SQLCipher Python binding (`sqlcipher3`).
The binding must link against the Termux SQLCipher library.

    pip install -r requirements.txt
    python -m pytest tests
    python app.py

## Encrypted database and configuration

SQLCipher is mandatory. The application refuses to fall back to ordinary SQLite.

On first launch, the application automatically:
- creates `~/.config/manual34/.env` in Termux's private HOME;
- generates and persists a strong `DB_PASSWORD` if one is not already configured;
- defaults the database to `~/.local/share/manual34/tracker.db`;
- creates the database and schema encrypted on first connection.

Existing project `.env` files are imported once into the private configuration.
Existing `DB_PATH` and `DB_PASSWORD` values are preserved during that import.
Back up the private `.env`: losing its password makes the encrypted database
unrecoverable. Do not upload `.env` or share its contents.

To override the database path, edit the private configuration file, not a
project `.env` in Android shared storage.

## How they connect

The bot calls the site at `SITE_URL/api/bot/...`, authenticated by `BOT_SECRET`.
The bot never opens the database.

## License

Released under the [MIT License](LICENSE).

---

<a name="فارسی"></a>
# فارسی

«رهگیر مرسوله پست ایران» یک وب‌اپلیکیشن خودمیزبان است که مرسوله‌های پستی ایران
(tracking.post.ir) را رهگیری می‌کند و همان داده‌ها را از طریق ربات تلگرام نیز
ارائه می‌دهد. همهٔ اطلاعات در یک پایگاه‌دادهٔ **رمزنگاری‌شده با SQLCipher**
نگهداری می‌شود و برنامه هرگز به SQLite معمولی (بدون رمزنگاری) باز نمی‌گردد.

- راه‌اندازی و امکانات وب‌سایت: [README_SITE.md](README_SITE.md)
- راه‌اندازی و دستورهای ربات: [bot/README.md](bot/README.md)

## امکانات

- رهگیری مرسوله با خط زمانی کامل وضعیت‌ها و نمای رسید.
- رابط وب: حساب‌ها، ثبت‌نام، مرسوله‌های هر کاربر، اعلان‌ها، تنظیمات،
  مدیریت پروکسی و پنل مدیر.
- ربات تلگرام که رهگیری و اعلان‌ها را از همان بک‌اند همگام نگه می‌دارد.
- مدیریت خودکار و دستی (حل توسط انسان) کد امنیتی (CAPTCHA).
- بررسی‌های زمان‌بندی‌شده / هر ساعت در پس‌زمینه.
- کدهای منقضی‌شده و نامعتبر شناسایی و به‌عنوان وضعیت نهایی پردازش می‌شوند.
- پشتیبانی از پروکسی با سنجش تأخیر (ping) و انتقال خودکار (failover).
- همهٔ داده‌ها روی سرور خودتان می‌ماند؛ ربات هرگز مستقیماً پایگاه‌داده را باز نمی‌کند.

## شروع سریع (Termux)

وابستگی‌های برنامه و binding مربوط به SQLCipher یعنی بستهٔ `sqlcipher3` را
نصب کنید. این binding باید به کتابخانهٔ SQLCipher در Termux متصل باشد.

    pip install -r requirements.txt
    python -m pytest tests
    python app.py

## پایگاه‌دادهٔ رمزنگاری‌شده و پیکربندی

استفاده از SQLCipher اجباری است و برنامه به SQLite معمولی باز نمی‌گردد.

در نخستین اجرا، برنامه به‌طور خودکار:
- فایل `~/.config/manual34/.env` را در HOME خصوصی Termux می‌سازد؛
- اگر `DB_PASSWORD` تنظیم نشده باشد، یک رمز قوی تولید و ذخیره می‌کند؛
- مسیر پیش‌فرض پایگاه‌داده را روی `~/.local/share/manual34/tracker.db` قرار می‌دهد؛
- پایگاه‌داده و ساختار آن را در نخستین اتصال به‌صورت رمزنگاری‌شده ایجاد می‌کند.

فایل‌های `.env` موجود در پروژه یک‌بار به پیکربندی خصوصی منتقل می‌شوند.
مقادیر موجود `DB_PATH` و `DB_PASSWORD` در این انتقال حفظ می‌شوند.
از فایل `.env` خصوصی نسخهٔ پشتیبان بگیرید؛ از دست دادن رمز آن، بازیابی
پایگاه‌دادهٔ رمزنگاری‌شده را غیرممکن می‌کند. فایل `.env` را بارگذاری نکنید و
محتوای آن را به‌اشتراک نگذارید.

برای تغییر مسیر پایگاه‌داده، فایل پیکربندی خصوصی را ویرایش کنید، نه فایل
`.env` پروژه در حافظهٔ اشتراکی اندروید.

## نحوهٔ اتصال

ربات با `SITE_URL/api/bot/...` به سایت متصل می‌شود و با `BOT_SECRET` احراز هویت
می‌گردد. ربات هرگز مستقیماً پایگاه‌داده را باز نمی‌کند.

## مجوز

این پروژه تحت [مجوز MIT](LICENSE) منتشر شده است.
