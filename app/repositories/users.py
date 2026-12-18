import sqlite3
import time
from typing import Any

from ..database import transaction

USER_FIELDS = {
    "first_name", "username", "display_name", "gender", "age", "province", "city", "coins",
    "lat", "lon", "photo_file_id", "photo_status", "is_exempt", "exempt_until", "silent_mode",
    "silent_until", "like_enabled", "alarm_profile_view", "alarm_like", "chat_filter", "inviter_id",
    "referral_entry_paid", "referral_complete_paid", "invite_count", "profile_complete", "last_seen",
}


class UserRepository:
    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

    def get(self, user_id: int) -> sqlite3.Row | None:
        return self.connection.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()

    def list(self, query: str = "", limit: int = 50) -> list[sqlite3.Row]:
        limit = max(1, min(int(limit), 200))
        if query.isdigit():
            return self.connection.execute(
                "SELECT * FROM users WHERE user_id = ? LIMIT ?", (int(query), limit)
            ).fetchall()
        return self.connection.execute(
            "SELECT * FROM users ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()

    def create(self, user_id: int, code: str, first_name: str, username: str, inviter_id: int = 0) -> None:
        self.connection.execute(
            "INSERT OR IGNORE INTO users(user_id,code,first_name,username,inviter_id,last_seen,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (user_id, code, first_name or "", username or "", inviter_id, int(time.time()), int(time.time())),
        )

    def update(self, user_id: int, **fields: Any) -> None:
        if not fields:
            return
        if fields.keys() - USER_FIELDS:
            raise ValueError("Unsupported user fields")
        assignments = ", ".join(f'"{name}" = ?' for name in fields)
        self.connection.execute(
            f"UPDATE users SET {assignments} WHERE user_id = ?", (*fields.values(), user_id)
        )

    def adjust_balance(self, user_id: int, amount: int) -> int:
        if amount < 0:
            result = self.connection.execute(
                "UPDATE users SET coins=coins+? WHERE user_id=? AND coins>=?",
                (amount, user_id, -amount),
            )
            if result.rowcount != 1:
                raise ValueError("Insufficient coin balance")
        else:
            self.connection.execute("UPDATE users SET coins = coins + ? WHERE user_id = ?", (amount, user_id))
        row = self.connection.execute("SELECT coins FROM users WHERE user_id = ?", (user_id,)).fetchone()
        return int(row["coins"]) if row else 0

    def charge_search_pair(self, user_id: int, user_cost: int, partner_id: int, partner_cost: int, session_id: str) -> None:
        with transaction(self.connection):
            for target_id, cost in ((user_id, user_cost), (partner_id, partner_cost)):
                if cost <= 0:
                    continue
                key = f"search:{session_id}:{target_id}"
                if self.connection.execute(
                    "SELECT 1 FROM coin_transactions WHERE idempotency_key=?", (key,)
                ).fetchone():
                    continue
                result = self.connection.execute(
                    "UPDATE users SET coins=coins-? WHERE user_id=? AND coins>=?",
                    (cost, target_id, cost),
                )
                if result.rowcount != 1:
                    raise ValueError("Insufficient coin balance")
                self.connection.execute(
                    "INSERT INTO coin_transactions(user_id,amount,reason,idempotency_key) VALUES(?,?,?,?)",
                    (target_id, -cost, "search", key),
                )

    def is_blocked_between(self, user_id: int, other_id: int) -> bool:
        return self.connection.execute(
            "SELECT 1 FROM blocks WHERE (owner_id=? AND target_id=?) OR (owner_id=? AND target_id=?)",
            (user_id, other_id, other_id, user_id),
        ).fetchone() is not None
