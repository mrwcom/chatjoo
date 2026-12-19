import sqlite3
import time
import math

from ..database import transaction
from ..repositories.chat_sessions import ChatSessionRepository
from ..repositories.relationships import RelationshipRepository
from ..repositories.users import UserRepository
from .users import validate_profile_update


class ChatService:
    def __init__(self, connection_factory, runtime_store):
        self.connection_factory = connection_factory
        self.runtime_store = runtime_store

    def register_or_refresh(self, *args, **kwargs):
        from .users import UserService

        return UserService(self.connection_factory).register_or_refresh(*args, **kwargs)

    def update_profile(self, user_id: int, **fields):
        normalized = validate_profile_update(fields)
        connection = self.connection_factory()
        try:
            with transaction(connection):
                UserRepository(connection).update(user_id, **normalized)
                current = UserRepository(connection).get(user_id)
                complete = bool(current["gender"] in ("male", "female") and 9 <= current["age"] <= 99 and current["province"] and current["city"])
                connection.execute(
                    "INSERT INTO user_preferences(user_id) VALUES(?) ON CONFLICT(user_id) DO NOTHING", (user_id,)
                )
                return complete
        finally:
            connection.close()

    def eligible(self, user_id: int, other_id: int) -> bool:
        if user_id == other_id:
            return False
        connection = self.connection_factory()
        try:
            users = connection.execute(
                "SELECT user_id,is_active,is_blocked,profile_complete FROM users WHERE user_id IN (?,?)",
                (user_id, other_id),
            ).fetchall()
            if len(users) != 2 or any(not row["is_active"] or row["is_blocked"] or not row["profile_complete"] for row in users):
                return False
            preferences = connection.execute(
                "SELECT user_id,profile_visible FROM user_preferences WHERE user_id IN (?,?)", (user_id, other_id)
            ).fetchall()
            if any(not row["profile_visible"] for row in preferences):
                return False
            if UserRepository(connection).is_blocked_between(user_id, other_id):
                return False
            return not bool(ChatSessionRepository(connection).active_for(user_id)) and not bool(ChatSessionRepository(connection).active_for(other_id))
        finally:
            connection.close()

    async def pair(self, user_id: int, other_id: int, user_cost: int = 0, other_cost: int = 0) -> str:
        if not self.runtime_store:
            raise RuntimeError("Redis matchmaking is unavailable")
        if not self.eligible(user_id, other_id):
            raise ValueError("Users are not eligible to chat")
        if not await self.runtime_store.is_online(user_id) or not await self.runtime_store.is_online(other_id):
            raise ValueError("Both users must be online")
        session_id = await self.runtime_store.pair_searches(user_id, other_id)
        if not session_id:
            raise ValueError("A user was already matched or left the queue")
        connection = self.connection_factory()
        try:
            ChatSessionRepository(connection).create(
                session_id, user_id, other_id, costs={user_id: user_cost, other_id: other_cost}
            )
            return session_id
        except Exception:
            await self.runtime_store.end_chat(user_id, other_id, session_id)
            raise
        finally:
            connection.close()

    async def queue_user(self, user_id: int, criteria: dict) -> list[tuple[int, dict]]:
        if not self.runtime_store:
            raise RuntimeError("Redis matchmaking is unavailable")
        await self.runtime_store.touch_presence(user_id)
        runtime_pair = await self.runtime_store.session_participants(user_id)
        if runtime_pair:
            session_id, participants = runtime_pair
            valid = False
            durable_session = False
            if len(participants) == 2:
                connection = self.connection_factory()
                try:
                    repository = ChatSessionRepository(connection)
                    durable_session = repository.validate_participants(
                        session_id, participants[0], participants[1]
                    )
                    valid = durable_session and self.eligible_for_active_session(
                        connection, session_id, participants[0], participants[1]
                    )
                finally:
                    connection.close()
            if not valid:
                if durable_session:
                    if not await self.end(user_id, session_id):
                        raise RuntimeError("The active chat is currently changing; retry matchmaking")
                else:
                    if len(participants) == 2:
                        await self.runtime_store.end_chat(participants[0], participants[1], session_id)
                    else:
                        await self.runtime_store.end_chat(user_id, user_id, session_id)
        if not self.eligible_self(user_id):
            raise ValueError("User is not eligible to search")
        await self.runtime_store.enqueue_search(user_id, criteria)
        async def candidate_eligible(candidate_id, candidate_criteria):
            return await self.runtime_store.is_online(candidate_id) and self.eligible(user_id, candidate_id) and self.matches(user_id, candidate_id, criteria.get("kind", "random")) and self.matches(candidate_id, user_id, candidate_criteria.get("kind", "random"))
        await self.runtime_store.remove_stale_searches(candidate_eligible, preserve_user_id=user_id)
        return await self.runtime_store.search_candidates(user_id)

    def eligible_self(self, user_id: int) -> bool:
        connection = self.connection_factory()
        try:
            row = connection.execute(
                "SELECT is_active,is_blocked,profile_complete FROM users WHERE user_id=?", (user_id,)
            ).fetchone()
            pref = connection.execute("SELECT profile_visible FROM user_preferences WHERE user_id=?", (user_id,)).fetchone()
            return bool(row and row["is_active"] and not row["is_blocked"] and row["profile_complete"] and (not pref or pref["profile_visible"]) and not ChatSessionRepository(connection).active_for(user_id))
        finally:
            connection.close()

    def matches(self, user_id: int, other_id: int, kind: str) -> bool:
        connection = self.connection_factory()
        try:
            a = connection.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
            b = connection.execute("SELECT * FROM users WHERE user_id=?", (other_id,)).fetchone()
            if not a or not b:
                return False
            if kind == "girl":
                return b["gender"] == "female"
            if kind == "boy":
                return b["gender"] == "male"
            if kind == "sameage":
                return a["age"] > 0 and b["age"] > 0 and abs(a["age"] - b["age"]) <= 2
            if kind == "nearby":
                if a["lat"] is None or b["lat"] is None:
                    return False
                lat1, lon1, lat2, lon2 = map(math.radians, (a["lat"], a["lon"], b["lat"], b["lon"]))
                dlat, dlon = lat2 - lat1, lon2 - lon1
                arc = 2 * math.asin(math.sqrt(
                    math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
                ))
                return 6371 * arc <= 50
            return kind == "random"
        finally:
            connection.close()

    async def start_direct(self, user_id: int, other_id: int, cost: int = 0) -> str:
        if not self.runtime_store:
            raise RuntimeError("Redis chat coordination is unavailable")
        if not self.eligible(user_id, other_id):
            raise ValueError("Users are not eligible to chat")
        session_id = await self.runtime_store.set_active_chat(user_id, other_id)
        if not session_id:
            raise ValueError("A user already has an active chat")
        connection = self.connection_factory()
        try:
            ChatSessionRepository(connection).create(session_id, user_id, other_id, costs={user_id: cost})
            return session_id
        except Exception:
            await self.runtime_store.end_chat(user_id, other_id, session_id)
            raise
        finally:
            connection.close()

    def active_for(self, user_id: int):
        connection = self.connection_factory()
        try:
            row = ChatSessionRepository(connection).active_for(user_id)
            return dict(row) if row else None
        finally:
            connection.close()

    async def validate_relay(self, session_id: str, sender_id: int, recipient_id: int) -> bool:
        connection = self.connection_factory()
        try:
            if not ChatSessionRepository(connection).validate_participants(session_id, sender_id, recipient_id):
                return False
            if not self.eligible_for_active_session(connection, session_id, sender_id, recipient_id):
                return False
        finally:
            connection.close()
        if not self.runtime_store:
            return False
        return await self.runtime_store.active_session(sender_id, recipient_id) == session_id

    async def reconcile(self, user_id: int) -> None:
        session = self.active_for(user_id)
        if not session or not self.runtime_store:
            return
        try:
            active = await self.runtime_store.active_session(session["user_a"], session["user_b"])
        except Exception:
            return  # An outage is not proof of expiration; deny relay until recovery.
        if active != session["id"]:
            await self.end(user_id, session["id"])

    async def relay(self, bot, message, sender_id: int) -> bool:
        from telegram.error import Forbidden, TelegramError

        session = self.active_for(sender_id)
        if not session or message.from_user.id != sender_id or message.chat_id != sender_id:
            return False
        supported = ("text", "photo", "video", "voice", "sticker", "document", "audio", "animation", "video_note")
        if not any(getattr(message, field, None) for field in supported):
            return False
        partner_id = session["user_b"] if session["user_a"] == sender_id else session["user_a"]
        token = await self.runtime_store.acquire_lock(f"session:{session['id']}", ttl=30)
        if not token:
            return False
        unavailable = False
        try:
            if not await self.validate_relay(session["id"], sender_id, partner_id):
                await self.end(sender_id, session["id"], lock_token=token)
                return False
            if not await self.runtime_store.allow_rate(sender_id, "message", 30, 10):
                return False
            sent = await bot.copy_message(chat_id=partner_id, from_chat_id=message.chat_id,
                                          message_id=message.message_id, protect_content=True)
        except Forbidden:
            unavailable = True
            return False
        except TelegramError:
            return False
        finally:
            try:
                await self.runtime_store.release_lock(f"session:{session['id']}", token)
            except Exception:
                pass
            if unavailable:
                await self.end(sender_id, session["id"])
        connection = self.connection_factory()
        try:
            with transaction(connection):
                connection.execute(
                    "INSERT INTO relay(sender_id,partner_id,partner_msg_id,created_at,session_id) VALUES(?,?,?,?,?)",
                    (sender_id, partner_id, sent.message_id, int(time.time()), session["id"]),
                )
        finally:
            connection.close()
        return True

    @staticmethod
    def eligible_for_active_session(connection, session_id: str, sender_id: int, recipient_id: int) -> bool:
        users = connection.execute(
            "SELECT user_id,is_active,is_blocked FROM users WHERE user_id IN (?,?)", (sender_id, recipient_id)
        ).fetchall()
        return len(users) == 2 and all(row["is_active"] and not row["is_blocked"] for row in users) and not UserRepository(connection).is_blocked_between(sender_id, recipient_id)

    async def end(self, user_id: int, session_id: str | None = None, lock_token: str | None = None) -> dict | None:
        owns_lock = lock_token is None
        initial = self.active_for(user_id)
        if not initial or (session_id and initial["id"] != session_id):
            return None
        session_id = initial["id"]
        if self.runtime_store and owns_lock:
            try:
                lock_token = await self.runtime_store.acquire_lock(f"session:{session_id}", ttl=30)
                if not lock_token:
                    return None
            except Exception:
                lock_token = None
        connection = self.connection_factory()
        result = None
        try:
            repository = ChatSessionRepository(connection)
            session = repository.active_for(user_id)
            if session and session["id"] == session_id:
                ended = repository.end(session["id"], user_id)
                result = dict(ended) if ended else None
        finally:
            connection.close()
        if not result:
            if lock_token and owns_lock:
                try:
                    await self.runtime_store.release_lock(f"session:{session_id}", lock_token)
                except Exception:
                    pass
            return None
        if self.runtime_store:
            try:
                await self.runtime_store.end_chat(result["user_a"], result["user_b"], result["id"])
            except Exception:
                # Durable state is already ended; remaining Redis keys expire by TTL.
                pass
        if lock_token and owns_lock:
            try:
                await self.runtime_store.release_lock(f"session:{result['id']}", lock_token)
            except Exception:
                pass
        return result

    def report(self, reporter_id: int, reported_id: int, session_id: str, reason: str = "user_report") -> int:
        connection = self.connection_factory()
        try:
            with transaction(connection):
                session = connection.execute(
                    "SELECT 1 FROM chat_sessions WHERE id=? AND status IN ('active','ended') AND "
                    "((user_a=? AND user_b=?) OR (user_a=? AND user_b=?))",
                    (session_id, reporter_id, reported_id, reported_id, reporter_id),
                ).fetchone()
                if not session:
                    raise ValueError("Report target was not a participant in this session")
                if connection.execute("SELECT 1 FROM reports WHERE reporter_id=? AND session_id=?", (reporter_id, session_id)).fetchone():
                    raise ValueError("This chat has already been reported")
                return RelationshipRepository(connection).create_report(reporter_id, reported_id, session_id, reason)
        finally:
            connection.close()

    async def block(self, user_id: int, target_id: int) -> bool:
        current = self.active_for(user_id)
        token = None
        if current and self.runtime_store:
            try:
                token = await self.runtime_store.acquire_lock(f"session:{current['id']}", ttl=30)
            except Exception as exc:
                raise RuntimeError("Chat coordination is unavailable") from exc
            if not token:
                raise RuntimeError("Chat is processing a message; retry the block")
        connection = self.connection_factory()
        try:
            with transaction(connection):
                if user_id == target_id or not UserRepository(connection).get(target_id):
                    raise ValueError("Invalid block target")
                return RelationshipRepository(connection).add_block(user_id, target_id)
        finally:
            connection.close()
            if token:
                try:
                    await self.runtime_store.release_lock(f"session:{current['id']}", token)
                except Exception:
                    pass

    def close_active_on_restart(self) -> int:
        connection = self.connection_factory()
        try:
            return ChatSessionRepository(connection).end_all_active()
        finally:
            connection.close()

    def set_profile_visible(self, user_id: int, visible: bool) -> None:
        connection = self.connection_factory()
        try:
            with transaction(connection):
                connection.execute(
                    "INSERT INTO user_preferences(user_id,profile_visible) VALUES(?,?) "
                    "ON CONFLICT(user_id) DO UPDATE SET profile_visible=excluded.profile_visible,updated_at=unixepoch()",
                    (user_id, int(visible)),
                )
        finally:
            connection.close()

    def set_account_active(self, user_id: int, active: bool) -> None:
        connection = self.connection_factory()
        try:
            with transaction(connection):
                connection.execute("UPDATE users SET is_active=? WHERE user_id=?", (int(active), user_id))
        finally:
            connection.close()
