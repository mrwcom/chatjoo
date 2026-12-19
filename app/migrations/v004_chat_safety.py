"""Add account activity and session-bound report integrity."""

import sqlite3


def up(connection: sqlite3.Connection) -> None:
    user_columns = {row["name"] for row in connection.execute('PRAGMA table_info("users")')}
    if "is_active" not in user_columns:
        connection.execute("ALTER TABLE users ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0,1))")

    report_columns = {row["name"] for row in connection.execute('PRAGMA table_info("reports")')}
    if "session_id" not in report_columns:
        connection.execute(
            "ALTER TABLE reports ADD COLUMN session_id TEXT REFERENCES chat_sessions(id) ON DELETE SET NULL"
        )
    connection.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_reports_reporter_session "
        "ON reports(reporter_id,session_id) WHERE session_id IS NOT NULL"
    )
    connection.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_chat_sessions_active_user_a "
        "ON chat_sessions(user_a) WHERE status='active'"
    )
    connection.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_chat_sessions_active_user_b "
        "ON chat_sessions(user_b) WHERE status='active'"
    )
    connection.execute("CREATE INDEX IF NOT EXISTS ix_chat_sessions_status_started ON chat_sessions(status,started_at)")
    connection.execute("""CREATE TRIGGER chat_session_exclusive_insert BEFORE INSERT ON chat_sessions
        WHEN NEW.status='active' AND EXISTS (
            SELECT 1 FROM chat_sessions WHERE status='active' AND
            (user_a IN (NEW.user_a,NEW.user_b) OR user_b IN (NEW.user_a,NEW.user_b)))
        BEGIN SELECT RAISE(ABORT,'Participant already has an active session'); END""")
    connection.execute("""CREATE TRIGGER chat_session_exclusive_update BEFORE UPDATE ON chat_sessions
        WHEN NEW.status='active' AND EXISTS (
            SELECT 1 FROM chat_sessions WHERE id<>NEW.id AND status='active' AND
            (user_a IN (NEW.user_a,NEW.user_b) OR user_b IN (NEW.user_a,NEW.user_b)))
        BEGIN SELECT RAISE(ABORT,'Participant already has an active session'); END""")
    connection.execute("ALTER TABLE relay ADD COLUMN session_id TEXT REFERENCES chat_sessions(id)")
