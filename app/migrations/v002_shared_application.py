"""Add shared API, accounting, moderation and durable job tables."""

import sqlite3


def _add_column(connection: sqlite3.Connection, table: str, definition: str) -> None:
    name = definition.split()[0]
    columns = {row["name"] for row in connection.execute(f'PRAGMA table_info("{table}")')}
    if name not in columns:
        connection.execute(f'ALTER TABLE "{table}" ADD COLUMN {definition}')


def up(connection: sqlite3.Connection) -> None:
    user_columns = {row["name"] for row in connection.execute('PRAGMA table_info("users")')}
    if "user_id" not in user_columns:
        raise RuntimeError("Legacy users table is missing user_id; cannot preserve user identity")
    for column in (
        "code TEXT", "first_name TEXT NOT NULL DEFAULT ''", "username TEXT NOT NULL DEFAULT ''",
        "gender TEXT NOT NULL DEFAULT ''", "age INTEGER NOT NULL DEFAULT 0",
        "province TEXT NOT NULL DEFAULT ''", "city TEXT NOT NULL DEFAULT ''",
        "coins INTEGER NOT NULL DEFAULT 0", "lat REAL", "lon REAL", "photo_file_id TEXT NOT NULL DEFAULT ''",
        "is_exempt INTEGER NOT NULL DEFAULT 0", "exempt_until INTEGER NOT NULL DEFAULT 0",
        "silent_mode TEXT NOT NULL DEFAULT 'off'", "silent_until INTEGER NOT NULL DEFAULT 0",
        "like_enabled INTEGER NOT NULL DEFAULT 1", "alarm_profile_view INTEGER NOT NULL DEFAULT 0",
        "alarm_like INTEGER NOT NULL DEFAULT 0", "chat_filter INTEGER NOT NULL DEFAULT 0",
        "inviter_id INTEGER NOT NULL DEFAULT 0", "referral_entry_paid INTEGER NOT NULL DEFAULT 0",
        "referral_complete_paid INTEGER NOT NULL DEFAULT 0", "invite_count INTEGER NOT NULL DEFAULT 0",
        "profile_complete INTEGER NOT NULL DEFAULT 0", "last_seen INTEGER NOT NULL DEFAULT 0",
        "created_at INTEGER NOT NULL DEFAULT 0", "display_name TEXT NOT NULL DEFAULT ''",
        "photo_status TEXT NOT NULL DEFAULT 'none'",
        "is_blocked INTEGER NOT NULL DEFAULT 0 CHECK (is_blocked IN (0,1))",
    ):
        _add_column(connection, "users", column)
    connection.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_users_code ON users(code) WHERE code IS NOT NULL")

    statements = (
        """CREATE TABLE IF NOT EXISTS user_preferences (
            user_id INTEGER PRIMARY KEY REFERENCES users(user_id) ON DELETE CASCADE,
            profile_visible INTEGER NOT NULL DEFAULT 1 CHECK(profile_visible IN (0,1)),
            notifications_enabled INTEGER NOT NULL DEFAULT 1 CHECK(notifications_enabled IN (0,1)),
            updated_at INTEGER NOT NULL DEFAULT (unixepoch())
        )""",
        """CREATE TABLE IF NOT EXISTS coin_transactions (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE RESTRICT,
            amount INTEGER NOT NULL CHECK(amount <> 0),
            reason TEXT NOT NULL,
            idempotency_key TEXT NOT NULL UNIQUE,
            created_at INTEGER NOT NULL DEFAULT (unixepoch())
        )""",
        """CREATE TABLE IF NOT EXISTS payment_orders (
            id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE RESTRICT,
            provider TEXT NOT NULL,
            product_code TEXT NOT NULL,
            amount INTEGER NOT NULL CHECK(amount > 0),
            currency TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('pending','confirmed','failed','refunded')),
            idempotency_key TEXT NOT NULL UNIQUE,
            created_at INTEGER NOT NULL DEFAULT (unixepoch()),
            updated_at INTEGER NOT NULL DEFAULT (unixepoch())
        )""",
        """CREATE TABLE IF NOT EXISTS payment_events (
            id INTEGER PRIMARY KEY,
            order_id TEXT NOT NULL REFERENCES payment_orders(id) ON DELETE RESTRICT,
            provider TEXT NOT NULL,
            provider_event_id TEXT NOT NULL,
            payload TEXT NOT NULL DEFAULT '{}',
            received_at INTEGER NOT NULL DEFAULT (unixepoch()),
            UNIQUE(provider, provider_event_id)
        )""",
        """CREATE TABLE IF NOT EXISTS payment_fulfillments (
            id INTEGER PRIMARY KEY,
            order_id TEXT NOT NULL UNIQUE REFERENCES payment_orders(id) ON DELETE RESTRICT,
            user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE RESTRICT,
            coins INTEGER NOT NULL DEFAULT 0 CHECK(coins >= 0),
            fulfilled_at INTEGER NOT NULL DEFAULT (unixepoch())
        )""",
        """CREATE TABLE IF NOT EXISTS referrals (
            id INTEGER PRIMARY KEY,
            inviter_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE RESTRICT,
            invitee_id INTEGER NOT NULL UNIQUE REFERENCES users(user_id) ON DELETE RESTRICT,
            entry_rewarded INTEGER NOT NULL DEFAULT 0 CHECK(entry_rewarded IN (0,1)),
            completion_rewarded INTEGER NOT NULL DEFAULT 0 CHECK(completion_rewarded IN (0,1)),
            created_at INTEGER NOT NULL DEFAULT (unixepoch()),
            CHECK(inviter_id <> invitee_id)
        )""",
        """CREATE TABLE IF NOT EXISTS photo_reviews (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            file_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected')),
            reviewer_id INTEGER,
            review_note TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL DEFAULT (unixepoch()),
            reviewed_at INTEGER
        )""",
        """CREATE TABLE IF NOT EXISTS reports (
            id INTEGER PRIMARY KEY,
            reporter_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE RESTRICT,
            reported_user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE RESTRICT,
            reason TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','reviewed','dismissed','actioned')),
            created_at INTEGER NOT NULL DEFAULT (unixepoch()),
            reviewed_at INTEGER,
            reviewer_id INTEGER
        )""",
        """CREATE TABLE IF NOT EXISTS chat_audit (
            id INTEGER PRIMARY KEY,
            chat_id TEXT NOT NULL,
            requester_id INTEGER NOT NULL,
            reason TEXT NOT NULL,
            access_mode TEXT NOT NULL CHECK(access_mode IN ('reported','mutual_consent')),
            granted_by INTEGER,
            created_at INTEGER NOT NULL DEFAULT (unixepoch())
        )""",
        """CREATE TABLE IF NOT EXISTS bot_settings (
            key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '', updated_at INTEGER NOT NULL DEFAULT (unixepoch())
        )""",
        """CREATE TABLE IF NOT EXISTS admin_users (
            admin_id INTEGER PRIMARY KEY,
            role TEXT NOT NULL DEFAULT 'admin',
            active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
            created_at INTEGER NOT NULL DEFAULT (unixepoch())
        )""",
        """CREATE TABLE IF NOT EXISTS admin_audit (
            id INTEGER PRIMARY KEY,
            admin_id INTEGER NOT NULL,
            action TEXT NOT NULL,
            target TEXT NOT NULL DEFAULT '',
            detail TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL DEFAULT (unixepoch())
        )""",
        """CREATE TABLE IF NOT EXISTS broadcast_jobs (
            id INTEGER PRIMARY KEY,
            admin_id INTEGER NOT NULL,
            source_chat_id INTEGER NOT NULL,
            source_message_id INTEGER NOT NULL,
            mode TEXT NOT NULL DEFAULT 'copy' CHECK(mode IN ('copy','forward')),
            status TEXT NOT NULL DEFAULT 'queued' CHECK(status IN ('queued','running','completed','failed')),
            total INTEGER NOT NULL DEFAULT 0 CHECK(total >= 0),
            sent INTEGER NOT NULL DEFAULT 0 CHECK(sent >= 0),
            failed INTEGER NOT NULL DEFAULT 0 CHECK(failed >= 0),
            created_at INTEGER NOT NULL DEFAULT (unixepoch())
        )""",
        """CREATE TABLE IF NOT EXISTS broadcast_recipients (
            id INTEGER PRIMARY KEY,
            job_id INTEGER NOT NULL REFERENCES broadcast_jobs(id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','sent','failed')),
            UNIQUE(job_id,user_id)
        )""",
        """CREATE TABLE IF NOT EXISTS chat_sessions (
            id TEXT PRIMARY KEY,
            user_a INTEGER NOT NULL REFERENCES users(user_id) ON DELETE RESTRICT,
            user_b INTEGER NOT NULL REFERENCES users(user_id) ON DELETE RESTRICT,
            status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','ended')),
            started_at INTEGER NOT NULL DEFAULT (unixepoch()),
            ended_at INTEGER,
            CHECK(user_a <> user_b)
        )""",
        """CREATE TABLE IF NOT EXISTS background_jobs (
            id INTEGER PRIMARY KEY,
            kind TEXT NOT NULL,
            payload TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'queued' CHECK(status IN ('queued','running','completed','failed')),
            attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
            available_at INTEGER NOT NULL DEFAULT (unixepoch()),
            created_at INTEGER NOT NULL DEFAULT (unixepoch())
        )""",
        "CREATE INDEX IF NOT EXISTS ix_users_created_at ON users(created_at)",
        "CREATE INDEX IF NOT EXISTS ix_photo_reviews_status_created ON photo_reviews(status,created_at)",
        "CREATE INDEX IF NOT EXISTS ix_payment_orders_user_status ON payment_orders(user_id,status)",
        "CREATE INDEX IF NOT EXISTS ix_reports_status_created ON reports(status,created_at)",
        "CREATE INDEX IF NOT EXISTS ix_background_jobs_status_available ON background_jobs(status,available_at)",
    )
    for statement in statements:
        connection.execute(statement)

    # Preserve each pre-existing balance as an opening position; never infer its origin.
    connection.execute(
        "INSERT OR IGNORE INTO coin_transactions(user_id,amount,reason,idempotency_key) "
        "SELECT user_id,coins,'opening_balance','opening:' || user_id FROM users WHERE coins <> 0"
    )
