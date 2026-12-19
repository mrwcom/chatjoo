import sqlite3
import time
from uuid import UUID

from ..database import transaction
from .users import UserRepository


class ChatSessionRepository:
    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

    @staticmethod
    def canonical_pair(user_a: int, user_b: int) -> tuple[int, int]:
        if user_a == user_b:
            raise ValueError("Cannot create a chat with yourself")
        return tuple(sorted((int(user_a), int(user_b))))

    def create(self, session_id: str, user_a: int, user_b: int, costs: dict[int, int] | None = None) -> bool:
        UUID(session_id)
        user_a, user_b = self.canonical_pair(user_a, user_b)
        with transaction(self.connection):
            users = self.connection.execute(
                "SELECT user_id,is_active,is_blocked,profile_complete FROM users WHERE user_id IN (?,?)",
                (user_a, user_b),
            ).fetchall()
            by_id = {row["user_id"]: row for row in users}
            if len(by_id) != 2 or any(not row["is_active"] or row["is_blocked"] or not row["profile_complete"] for row in by_id.values()):
                raise ValueError("Both users must have active, complete profiles")
            preferences = self.connection.execute(
                "SELECT user_id,profile_visible FROM user_preferences WHERE user_id IN (?,?)", (user_a, user_b)
            ).fetchall()
            if any(not row["profile_visible"] for row in preferences):
                raise ValueError("A participant has disabled profile visibility")
            if UserRepository(self.connection).is_blocked_between(user_a, user_b):
                raise ValueError("Blocked users cannot be paired")
            active = self.connection.execute(
                "SELECT 1 FROM chat_sessions WHERE status='active' AND (user_a IN (?,?) OR user_b IN (?,?)) LIMIT 1",
                (user_a, user_b, user_a, user_b),
            ).fetchone()
            if active:
                raise ValueError("A participant already has an active chat")
            for user_id, cost in (costs or {}).items():
                if cost <= 0:
                    continue
                key = f"search:{session_id}:{user_id}"
                if self.connection.execute("SELECT 1 FROM coin_transactions WHERE idempotency_key=?", (key,)).fetchone():
                    continue
                charged = self.connection.execute(
                    "UPDATE users SET coins=coins-? WHERE user_id=? AND coins>=?", (cost, user_id, cost)
                )
                if charged.rowcount != 1:
                    raise ValueError("Insufficient coin balance")
                self.connection.execute(
                    "INSERT INTO coin_transactions(user_id,amount,reason,idempotency_key) VALUES(?,?,?,?)",
                    (user_id, -cost, "search", key),
                )
            self.connection.execute(
                "INSERT INTO chat_sessions(id,user_a,user_b,status,started_at) VALUES(?,?,?,'active',?)",
                (session_id, user_a, user_b, int(time.time())),
            )
        return True

    def active_for(self, user_id: int) -> sqlite3.Row | None:
        return self.connection.execute(
            "SELECT * FROM chat_sessions WHERE status='active' AND (user_a=? OR user_b=?) ORDER BY started_at DESC LIMIT 1",
            (user_id, user_id),
        ).fetchone()

    def validate_participants(self, session_id: str, sender_id: int, recipient_id: int) -> bool:
        return self.connection.execute(
            "SELECT 1 FROM chat_sessions WHERE id=? AND status='active' AND "
            "((user_a=? AND user_b=?) OR (user_a=? AND user_b=?))",
            (session_id, sender_id, recipient_id, recipient_id, sender_id),
        ).fetchone() is not None

    def end(self, session_id: str, actor_id: int) -> sqlite3.Row | None:
        with transaction(self.connection):
            session = self.connection.execute(
                "SELECT * FROM chat_sessions WHERE id=? AND status='active' AND (user_a=? OR user_b=?)",
                (session_id, actor_id, actor_id),
            ).fetchone()
            if not session:
                return None
            updated = self.connection.execute(
                "UPDATE chat_sessions SET status='ended',ended_at=? WHERE id=? AND status='active'",
                (int(time.time()), session_id),
            )
            if updated.rowcount == 1:
                partner_id = session["user_a"] if session["user_b"] == actor_id else session["user_b"]
                now = int(time.time())
                self.connection.execute("INSERT INTO chats_done(user_id,partner_id,created_at) VALUES(?,?,?)", (actor_id, partner_id, now))
                self.connection.execute("INSERT INTO chats_done(user_id,partner_id,created_at) VALUES(?,?,?)", (partner_id, actor_id, now))
            return session if updated.rowcount == 1 else None

    def end_all_active(self) -> int:
        with transaction(self.connection):
            now = int(time.time())
            sessions = self.connection.execute("SELECT user_a,user_b FROM chat_sessions WHERE status='active'").fetchall()
            result = self.connection.execute(
                "UPDATE chat_sessions SET status='ended',ended_at=? WHERE status='active'",
                (now,),
            )
            for session in sessions:
                self.connection.execute("INSERT INTO chats_done(user_id,partner_id,created_at) VALUES(?,?,?)", (session["user_a"], session["user_b"], now))
                self.connection.execute("INSERT INTO chats_done(user_id,partner_id,created_at) VALUES(?,?,?)", (session["user_b"], session["user_a"], now))
            return result.rowcount

    def recent(self, limit: int = 100) -> list[sqlite3.Row]:
        return self.connection.execute(
            "SELECT id,user_a,user_b,status,started_at,ended_at FROM chat_sessions "
            "ORDER BY started_at DESC LIMIT ?", (max(1, min(int(limit), 500)),)
        ).fetchall()
