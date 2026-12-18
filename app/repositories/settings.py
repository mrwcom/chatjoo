import sqlite3
import time


class SettingsRepository:
    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

    def get(self, key: str, default: str | None = None) -> str | None:
        row = self.connection.execute("SELECT value FROM bot_settings WHERE key=?", (key,)).fetchone()
        return str(row["value"]) if row else default

    def all(self) -> dict[str, str]:
        return {row["key"]: row["value"] for row in self.connection.execute("SELECT key,value FROM bot_settings")}

    def set(self, key: str, value: str) -> None:
        self.connection.execute(
            "INSERT INTO bot_settings(key,value,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
            (key, value, int(time.time())),
        )
