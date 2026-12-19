# Chatjoo — استقرار SQLite و Redis

ربات تلگرام و Admin API از یک فایل SQLite و یک لایه اتصال/repository مشترک استفاده می‌کنند. SQLite تنها مرجع دائمی کاربران، روابط، موجودی سکه، تنظیمات، پرداخت‌ها، moderation و audit است. Redis فقط برای حضور، صف و جفت‌سازی موقت، قفل، cache، محدودسازی نرخ و اعلان موقت jobهاست.

کد Phase 03 اکنون ثبت/به‌روزرسانی کاربر، پروفایل، صف جستجوی Redis، نشست پایدار چت، relay ناشناس، block و report را به این معماری وصل می‌کند. این تغییرات تست شده‌اند اما Compose جدید هنوز deploy نشده و polling واقعی تلگرام اجرا نشده است؛ برای وضعیت دقیق [گزارش Phase 03](PHASE_03_REPORT.md) را ببین.

## راه‌اندازی

1. `.env.example` را به `.env` کپی و مقادیر محرمانه را با مقادیر قوی جایگزین کن. برای استفاده از Compose، `BOT_TOKEN`، `ADMIN_API_TOKEN` و `REDIS_PASSWORD` را تنظیم کن.
2. قبل از ارتقای فایل SQLite قدیمی، مراحل [راهنمای migration](SQLITE_MIGRATION_GUIDE.md) را اجرا کن. دیتابیس دارای migration معوق، بدون مسیر backup محافظت‌شده ارتقا پیدا نمی‌کند.
3. اجرا: `docker compose up -d --build`
4. API محلی روی `http://127.0.0.1:8088` در دسترس است؛ برای انتشار بیرونی TLS و reverse proxy لازم است.
5. وضعیت log و سرویس‌ها: `docker compose ps` و `docker compose logs admin_api bot migrate`.

هر دو سرویس `bot` و `admin_api` فایل `/data/chatjoo.sqlite3` را از volume مشترک `chatjoo_data` باز می‌کنند. سرویس یک‌باره `migrate` پیش از شروع آن‌ها migration را اعمال می‌کند. در اجرای مستقیم، ابتدا `python -m app.init_db` و سپس `python bot.py` یا `uvicorn app.api:app` اجرا شود.

## نگهداری داده

- فایل SQLite را با `sqlite3.Connection.backup()` یا روش سازگار با WAL پشتیبان بگیر؛ فایل اصلی، `-wal` و `-shm` را هنگام اجرای برنامه با کپی ساده جابه‌جا نکن.
- مسیر پیش‌فرض توسعه مطلق است و به `data/chatjoo.sqlite3` در ریشه پروژه resolve می‌شود. در Docker مقدار `CHATJOO_DATABASE_PATH=/data/chatjoo.sqlite3` است.
- برای backup، restore و ارتقای schema به `SQLITE_MIGRATION_GUIDE.md` مراجعه کن.
- volume قدیمی PostgreSQL با نام `chatjoo_postgres_data` حفظ شده و در profile اختیاری `legacy-preserve` قرار دارد؛ در معماری عادی استفاده نمی‌شود. آن را حذف نکن.
- Redis volume قدیمی `chatjoo_redis_data` نیز نگه‌داری می‌شود. از `docker compose down -v` استفاده نکن.

## تست

تست‌های ایزوله و بدون نیاز به دیتابیس/Redis سرویس‌شده: `python -m unittest discover -s tests -v`. تست‌ها از فایل‌های موقت استفاده می‌کنند.

محدودیت‌های عملیاتی و رفتار Redis در زمان قطعی در `SQLITE_ARCHITECTURE.md` و `REDIS_RUNTIME_DESIGN.md` ثبت شده‌اند.
