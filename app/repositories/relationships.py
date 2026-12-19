import sqlite3
import time


class RelationshipRepository:
    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

    def blocked_between(self, user_id: int, other_id: int) -> bool:
        return self.connection.execute(
            "SELECT 1 FROM blocks WHERE (owner_id=? AND target_id=?) OR (owner_id=? AND target_id=?)",
            (user_id, other_id, other_id, user_id),
        ).fetchone() is not None

    def add_block(self, owner_id: int, target_id: int) -> bool:
        if owner_id == target_id:
            raise ValueError("Cannot block yourself")
        cursor = self.connection.execute(
            "INSERT OR IGNORE INTO blocks(owner_id,target_id,created_at) VALUES(?,?,?)",
            (owner_id, target_id, int(time.time())),
        )
        return cursor.rowcount == 1

    def list_blocks(self, user_id: int) -> list[sqlite3.Row]:
        return self.connection.execute(
            "SELECT b.target_id,b.created_at,u.code,u.first_name FROM blocks b "
            "JOIN users u ON u.user_id=b.target_id WHERE b.owner_id=? ORDER BY b.created_at DESC",
            (user_id,),
        ).fetchall()

    def create_report(self, reporter_id: int, reported_user_id: int, session_id: str, reason: str) -> int:
        cursor = self.connection.execute(
            "INSERT INTO reports(reporter_id,reported_user_id,session_id,reason,status,created_at) "
            "VALUES(?,?,?,?,'pending',?)",
            (reporter_id, reported_user_id, session_id, reason[:500], int(time.time())),
        )
        return int(cursor.lastrowid)
