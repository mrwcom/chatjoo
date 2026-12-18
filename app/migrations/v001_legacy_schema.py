"""Baseline-compatible schema for existing bot installations."""

import sqlite3


def up(connection: sqlite3.Connection) -> None:
    connection.execute("""CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        code TEXT UNIQUE,
        first_name TEXT DEFAULT '', username TEXT DEFAULT '', gender TEXT DEFAULT '',
        age INTEGER DEFAULT 0, province TEXT DEFAULT '', city TEXT DEFAULT '', coins INTEGER DEFAULT 0,
        lat REAL, lon REAL, photo_file_id TEXT DEFAULT '', is_exempt INTEGER DEFAULT 0,
        exempt_until INTEGER DEFAULT 0, silent_mode TEXT DEFAULT 'off', silent_until INTEGER DEFAULT 0,
        like_enabled INTEGER DEFAULT 1, alarm_profile_view INTEGER DEFAULT 0, alarm_like INTEGER DEFAULT 0,
        chat_filter INTEGER DEFAULT 0, inviter_id INTEGER DEFAULT 0, referral_entry_paid INTEGER DEFAULT 0,
        referral_complete_paid INTEGER DEFAULT 0, invite_count INTEGER DEFAULT 0,
        profile_complete INTEGER DEFAULT 0, last_seen INTEGER DEFAULT 0, created_at INTEGER DEFAULT 0
    )""")
    connection.execute("""CREATE TABLE IF NOT EXISTS contacts (
        owner_id INTEGER, target_id INTEGER, created_at INTEGER,
        PRIMARY KEY (owner_id, target_id)
    )""")
    connection.execute("""CREATE TABLE IF NOT EXISTS likes (
        from_id INTEGER, to_id INTEGER, created_at INTEGER,
        PRIMARY KEY (from_id, to_id)
    )""")
    connection.execute("""CREATE TABLE IF NOT EXISTS blocks (
        owner_id INTEGER, target_id INTEGER, created_at INTEGER,
        PRIMARY KEY (owner_id, target_id)
    )""")
    connection.execute("""CREATE TABLE IF NOT EXISTS watches (
        watcher_id INTEGER, target_id INTEGER, kind TEXT,
        expires_at INTEGER, created_at INTEGER,
        PRIMARY KEY (watcher_id, target_id, kind)
    )""")
    connection.execute("""CREATE TABLE IF NOT EXISTS relay (
        id INTEGER PRIMARY KEY AUTOINCREMENT, sender_id INTEGER, partner_id INTEGER,
        partner_msg_id INTEGER, created_at INTEGER
    )""")
    connection.execute("""CREATE TABLE IF NOT EXISTS chats_done (
        user_id INTEGER, partner_id INTEGER, created_at INTEGER
    )""")
