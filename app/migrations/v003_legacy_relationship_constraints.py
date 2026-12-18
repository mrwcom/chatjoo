"""Add relational integrity to legacy relationship/history tables without dropping rows."""

import sqlite3


TABLES = {
    "contacts": ("owner_id", "target_id", "created_at"),
    "likes": ("from_id", "to_id", "created_at"),
    "blocks": ("owner_id", "target_id", "created_at"),
    "watches": ("watcher_id", "target_id", "kind", "expires_at", "created_at"),
    "relay": ("id", "sender_id", "partner_id", "partner_msg_id", "created_at"),
    "chats_done": ("rowid", "user_id", "partner_id", "created_at"),
}


def _orphan_count(connection: sqlite3.Connection, table: str, field: str) -> int:
    return connection.execute(
        f'SELECT COUNT(*) FROM "{table}" AS relation '
        f'LEFT JOIN users AS related_user ON related_user.user_id=relation."{field}" '
        f'WHERE relation."{field}" IS NOT NULL AND related_user.user_id IS NULL'
    ).fetchone()[0]


def up(connection: sqlite3.Connection) -> None:
    for table, columns in TABLES.items():
        actual_columns = {row["name"] for row in connection.execute(f'PRAGMA table_info("{table}")')}
        expected_columns = {"rowid" if field == "rowid" else field for field in columns}
        if table == "chats_done":
            expected_columns.remove("rowid")
        if actual_columns != expected_columns:
            raise RuntimeError(
                f"Cannot safely rebuild {table}: expected columns {sorted(expected_columns)}, "
                f"found {sorted(actual_columns)}; preserve and inspect this schema before upgrading"
            )
        user_fields = [field for field in columns if field in ("owner_id", "target_id", "from_id", "to_id", "watcher_id", "sender_id", "partner_id", "user_id")]
        for field in user_fields:
            count = _orphan_count(connection, table, field)
            if count:
                raise RuntimeError(f"Cannot add user foreign key: {table}.{field} has {count} orphan rows")

    connection.execute("ALTER TABLE contacts RENAME TO contacts_v2")
    connection.execute("""CREATE TABLE contacts (
        owner_id INTEGER REFERENCES users(user_id) ON DELETE CASCADE,
        target_id INTEGER REFERENCES users(user_id) ON DELETE CASCADE,
        created_at INTEGER,
        PRIMARY KEY(owner_id,target_id)
    )""")
    connection.execute("INSERT INTO contacts SELECT owner_id,target_id,created_at FROM contacts_v2")
    connection.execute("DROP TABLE contacts_v2")

    connection.execute("ALTER TABLE likes RENAME TO likes_v2")
    connection.execute("""CREATE TABLE likes (
        from_id INTEGER REFERENCES users(user_id) ON DELETE CASCADE,
        to_id INTEGER REFERENCES users(user_id) ON DELETE CASCADE,
        created_at INTEGER,
        PRIMARY KEY(from_id,to_id)
    )""")
    connection.execute("INSERT INTO likes SELECT from_id,to_id,created_at FROM likes_v2")
    connection.execute("DROP TABLE likes_v2")

    connection.execute("ALTER TABLE blocks RENAME TO blocks_v2")
    connection.execute("""CREATE TABLE blocks (
        owner_id INTEGER REFERENCES users(user_id) ON DELETE CASCADE,
        target_id INTEGER REFERENCES users(user_id) ON DELETE CASCADE,
        created_at INTEGER,
        PRIMARY KEY(owner_id,target_id)
    )""")
    connection.execute("INSERT INTO blocks SELECT owner_id,target_id,created_at FROM blocks_v2")
    connection.execute("DROP TABLE blocks_v2")

    connection.execute("ALTER TABLE watches RENAME TO watches_v2")
    connection.execute("""CREATE TABLE watches (
        watcher_id INTEGER REFERENCES users(user_id) ON DELETE CASCADE,
        target_id INTEGER REFERENCES users(user_id) ON DELETE CASCADE,
        kind TEXT, expires_at INTEGER, created_at INTEGER,
        PRIMARY KEY(watcher_id,target_id,kind)
    )""")
    connection.execute("INSERT INTO watches SELECT watcher_id,target_id,kind,expires_at,created_at FROM watches_v2")
    connection.execute("DROP TABLE watches_v2")

    connection.execute("ALTER TABLE relay RENAME TO relay_v2")
    connection.execute("""CREATE TABLE relay (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sender_id INTEGER REFERENCES users(user_id) ON DELETE CASCADE,
        partner_id INTEGER REFERENCES users(user_id) ON DELETE CASCADE,
        partner_msg_id INTEGER, created_at INTEGER
    )""")
    connection.execute("INSERT INTO relay SELECT id,sender_id,partner_id,partner_msg_id,created_at FROM relay_v2")
    connection.execute("DROP TABLE relay_v2")

    connection.execute("ALTER TABLE chats_done RENAME TO chats_done_v2")
    connection.execute("""CREATE TABLE chats_done (
        id INTEGER PRIMARY KEY,
        user_id INTEGER REFERENCES users(user_id) ON DELETE CASCADE,
        partner_id INTEGER REFERENCES users(user_id) ON DELETE CASCADE,
        created_at INTEGER
    )""")
    connection.execute("INSERT INTO chats_done(id,user_id,partner_id,created_at) SELECT rowid,user_id,partner_id,created_at FROM chats_done_v2")
    connection.execute("DROP TABLE chats_done_v2")
    connection.execute("CREATE INDEX IF NOT EXISTS ix_watches_target_expiry ON watches(target_id,expires_at)")
    connection.execute("CREATE INDEX IF NOT EXISTS ix_relay_sender_partner_id ON relay(sender_id,partner_id,id)")
    connection.execute("CREATE INDEX IF NOT EXISTS ix_chats_done_user_created ON chats_done(user_id,created_at)")
