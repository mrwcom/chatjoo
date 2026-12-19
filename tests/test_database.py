import asyncio
import json
import sqlite3
import tempfile
import threading
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

from app.database import connect, transaction
from app.migrations import migrate, prepare_database, schema_version
from app.repositories.settings import SettingsRepository
from app.repositories.users import UserRepository
from app.services.chat import ChatService
from app.services.users import UserService, validate_profile_update


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.path = Path(self.tempdir.name) / "phase2.sqlite3"

    def tearDown(self):
        self.tempdir.cleanup()

    def test_migration_preserves_legacy_user_and_adds_opening_balance(self):
        legacy = connect(self.path)
        from app.migrations.v001_legacy_schema import up

        up(legacy)
        legacy.execute("INSERT INTO users(user_id,code,coins) VALUES(501,'AbC12',77)")
        legacy.execute("INSERT INTO users(user_id,code,coins) VALUES(502,'Def34',12)")
        legacy.execute("INSERT INTO relay(sender_id,partner_id,partner_msg_id,created_at) VALUES(501,502,88,1234)")
        legacy.commit()
        legacy.close()

        self.assertEqual(migrate(self.path), 4)
        self.assertEqual(migrate(self.path), 4)
        self.assertEqual(schema_version(self.path), 4)
        db = connect(self.path)
        user = UserRepository(db).get(501)
        self.assertEqual((user["code"], user["coins"]), ("AbC12", 77))
        ledger = db.execute("SELECT amount,reason,idempotency_key FROM coin_transactions WHERE user_id=501").fetchone()
        self.assertEqual(tuple(ledger), (77, "opening_balance", "opening:501"))
        relay = db.execute("SELECT sender_id,partner_id,partner_msg_id,created_at,session_id FROM relay").fetchone()
        self.assertEqual(tuple(relay), (501, 502, 88, 1234, None))
        self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        db.close()

    def test_connection_pragmas_and_foreign_keys(self):
        migrate(self.path)
        db = connect(self.path)
        self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
        self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute("INSERT INTO user_preferences(user_id) VALUES(404)")
        db.close()

    def test_transaction_rolls_back(self):
        migrate(self.path)
        db = connect(self.path)
        with self.assertRaisesRegex(RuntimeError, "abort"):
            with transaction(db):
                db.execute("INSERT INTO users(user_id,code,coins) VALUES(1,'One',5)")
                raise RuntimeError("abort")
        self.assertIsNone(db.execute("SELECT 1 FROM users WHERE user_id=1").fetchone())
        db.close()

    def test_legacy_relationships_gain_foreign_keys_and_cascade(self):
        migrate(self.path)
        db = connect(self.path)
        db.executemany(
            "INSERT INTO users(user_id,code) VALUES(?,?)", ((1, "One"), (2, "Two"))
        )
        db.execute("INSERT INTO contacts(owner_id,target_id,created_at) VALUES(1,2,100)")
        db.commit()
        self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        db.execute("DELETE FROM users WHERE user_id=1")
        db.commit()
        self.assertEqual(db.execute("SELECT COUNT(*) FROM contacts").fetchone()[0], 0)
        db.close()

    def test_orphan_legacy_relation_blocks_migration_without_data_loss(self):
        from app.migrations.v001_legacy_schema import up

        db = connect(self.path)
        up(db)
        db.execute("INSERT INTO contacts(owner_id,target_id,created_at) VALUES(10,20,100)")
        db.commit()
        db.close()
        backup = Path(self.tempdir.name) / "orphan-original.sqlite3"
        with self.assertRaisesRegex(RuntimeError, "orphan rows"):
            prepare_database(self.path, backup)
        original = connect(self.path)
        copied = connect(backup)
        self.assertEqual(original.execute("SELECT COUNT(*) FROM contacts").fetchone()[0], 1)
        self.assertEqual(copied.execute("SELECT COUNT(*) FROM contacts").fetchone()[0], 1)
        self.assertEqual(schema_version(self.path), 0)
        original.close()
        copied.close()

    def test_concurrent_writers_complete_with_busy_timeout(self):
        migrate(self.path)
        seed = connect(self.path)
        seed.execute("INSERT INTO users(user_id,code,coins) VALUES(1,'Writer',0)")
        seed.commit()
        seed.close()
        errors = []

        def write_many():
            try:
                db = connect(self.path)
                for _ in range(15):
                    with transaction(db):
                        db.execute("UPDATE users SET coins=coins+1 WHERE user_id=1")
                db.close()
            except Exception as exc:  # surfaced in the parent test
                errors.append(exc)

        threads = [threading.Thread(target=write_many) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        db = connect(self.path)
        self.assertEqual(db.execute("SELECT coins FROM users WHERE user_id=1").fetchone()[0], 60)
        db.close()

    def test_locked_writer_fails_cleanly_when_timeout_is_zero(self):
        migrate(self.path)
        first = connect(self.path)
        second = connect(self.path)
        first.execute("BEGIN IMMEDIATE")
        second.execute("PRAGMA busy_timeout=0")
        with self.assertRaises(sqlite3.OperationalError):
            with transaction(second):
                second.execute("INSERT INTO users(user_id,code) VALUES(1,'Locked')")
        first.rollback()
        self.assertIsNone(second.execute("SELECT 1 FROM users WHERE user_id=1").fetchone())
        first.close()
        second.close()

    def test_pair_coin_charge_is_atomic_and_idempotent(self):
        migrate(self.path)
        db = connect(self.path)
        db.executemany(
            "INSERT INTO users(user_id,code,coins) VALUES(?,?,?)",
            ((1, "First", 5), (2, "Second", 1)),
        )
        db.commit()
        repo = UserRepository(db)
        repo.charge_search_pair(1, 2, 2, 1, "session-one")
        repo.charge_search_pair(1, 2, 2, 1, "session-one")
        self.assertEqual(db.execute("SELECT coins FROM users ORDER BY user_id").fetchall()[0][0], 3)
        self.assertEqual(db.execute("SELECT coins FROM users WHERE user_id=2").fetchone()[0], 0)
        before = db.execute("SELECT coins FROM users WHERE user_id=1").fetchone()[0]
        with self.assertRaisesRegex(ValueError, "Insufficient"):
            repo.charge_search_pair(1, 1, 2, 1, "session-two")
        self.assertEqual(db.execute("SELECT coins FROM users WHERE user_id=1").fetchone()[0], before)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM coin_transactions").fetchone()[0], 2)
        db.close()

    def test_migration_failure_rolls_back_version_and_schema(self):
        import app.migrations as migrations

        def fail(connection):
            connection.execute("CREATE TABLE should_rollback(id INTEGER)")
            raise ValueError("bad migration")

        with patch.object(migrations, "MIGRATIONS", ((99, "failure", fail),)):
            with self.assertRaisesRegex(RuntimeError, "bad migration"):
                migrate(self.path)
        db = connect(self.path)
        self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='should_rollback'").fetchone())
        self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='schema_migrations'").fetchone())
        db.close()

    def test_populated_legacy_database_requires_and_keeps_pristine_backup(self):
        from app.migrations.v001_legacy_schema import up

        legacy = connect(self.path)
        up(legacy)
        legacy.execute("INSERT INTO users(user_id,code,coins) VALUES(7,'Legacy',42)")
        legacy.commit()
        legacy.close()
        with self.assertRaisesRegex(RuntimeError, "requires CHATJOO_MIGRATION_BACKUP"):
            prepare_database(self.path)
        self.assertEqual(schema_version(self.path), 0)

        backup = Path(self.tempdir.name) / "verified-original.sqlite3"
        prepare_database(self.path, backup)
        self.assertEqual(schema_version(self.path), 4)
        self.assertEqual(schema_version(backup), 0)
        before = connect(backup)
        after = connect(self.path)
        self.assertEqual(before.execute("SELECT coins FROM users WHERE user_id=7").fetchone()[0], 42)
        self.assertEqual(after.execute("SELECT coins FROM users WHERE user_id=7").fetchone()[0], 42)
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        before.close()
        after.close()


class SharedIntegrationTests(unittest.TestCase):
    def test_registration_refresh_preserves_balance_preferences_and_status(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "registration.sqlite3"
            migrate(path)
            codes = iter(("Code1",))
            service = UserService(lambda: connect(path), code_factory=lambda: next(codes))
            user, created = service.register_or_refresh(501, "First", "first")
            self.assertTrue(created)
            self.assertEqual(user["code"], "Code1")
            db = connect(path)
            db.execute("UPDATE users SET coins=88,is_active=0,is_blocked=1 WHERE user_id=501")
            db.execute("UPDATE user_preferences SET profile_visible=0 WHERE user_id=501")
            db.commit()
            db.close()
            refreshed, created = service.register_or_refresh(501, "Updated", "updated")
            self.assertFalse(created)
            self.assertEqual((refreshed["first_name"], refreshed["username"]), ("Updated", "updated"))
            self.assertEqual((refreshed["coins"], refreshed["is_active"], refreshed["is_blocked"]), (88, 0, 1))
            check = connect(path)
            self.assertEqual(check.execute("SELECT profile_visible FROM user_preferences WHERE user_id=501").fetchone()[0], 0)
            check.close()

    def test_bot_update_registration_middleware_uses_shared_database(self):
        import bot

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "middleware.sqlite3"
            migrate(path)
            original_path = bot.DB_PATH
            bot.DB_PATH = str(path)
            user = SimpleNamespace(id=6611, first_name="Original", username="old")
            context = SimpleNamespace()
            try:
                update = SimpleNamespace(effective_user=user, effective_message=SimpleNamespace(text="/profile"))
                asyncio.run(bot.ensure_registered(update, context))
                user.first_name = "Refreshed"
                user.username = "new"
                asyncio.run(bot.ensure_registered(update, context))
                db = connect(path)
                row = db.execute("SELECT first_name,username,coins FROM users WHERE user_id=6611").fetchone()
                db.close()
                self.assertEqual(tuple(row), ("Refreshed", "new", 0))
            finally:
                bot.DB_PATH = original_path

    def test_profile_validation_and_atomic_completion_rewards(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profile.sqlite3"
            migrate(path)
            codes = iter(("Code1", "Code2"))
            service = UserService(lambda: connect(path), code_factory=lambda: next(codes))
            service.register_or_refresh(502, "Inviter", "inviter")
            service.register_or_refresh(501, "First", "first", inviter_id=502)
            chat = ChatService(lambda: connect(path), None)
            with self.assertRaises(ValueError):
                validate_profile_update({"gender": "unknown"})
            with self.assertRaises(ValueError):
                validate_profile_update({"age": 8})
            chat.update_profile(501, gender="female", age=25, province="Tehran", city="Tehran")
            completed, balance, inviter = service.complete_profile(501, 5, 3)
            self.assertTrue(completed)
            self.assertEqual((balance, inviter), (5, 502))
            self.assertEqual(service.complete_profile(501, 5, 3), (False, 5, None))
            check = connect(path)
            self.assertEqual(check.execute("SELECT coins FROM users WHERE user_id=502").fetchone()[0], 23)
            referral = check.execute("SELECT entry_rewarded,completion_rewarded FROM referrals WHERE invitee_id=501").fetchone()
            self.assertEqual(tuple(referral), (1, 1))
            check.close()

    def test_chat_pair_session_lifecycle_blocking_and_reports(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "chat.sqlite3"
            migrate(path)
            db = connect(path)
            db.executemany(
                "INSERT INTO users(user_id,code,first_name,gender,age,province,city,coins,profile_complete) "
                "VALUES(?,?,?,?,?,?,?,?,1)",
                ((1, "User1", "One", "female", 25, "Tehran", "Tehran", 10),
                 (2, "User2", "Two", "male", 26, "Tehran", "Tehran", 4)),
            )
            db.executemany("INSERT INTO user_preferences(user_id) VALUES(?)", ((1,), (2,)))
            db.commit()
            db.close()
            from app.redis_store import RuntimeStore

            store = RuntimeStore(FakeRedis())
            service = ChatService(lambda: connect(path), store)

            async def scenario():
                await service.queue_user(1, {"kind": "random", "cost": 2})
                await service.queue_user(2, {"kind": "random", "cost": 1})
                session_id = await service.pair(1, 2, 2, 1)
                self.assertTrue(await service.validate_relay(session_id, 1, 2))
                with self.assertRaises(ValueError):
                    await service.pair(1, 2)
                report_id = service.report(1, 2, session_id, "safety report")
                self.assertGreater(report_id, 0)
                with self.assertRaises(ValueError):
                    service.report(1, 2, session_id, "duplicate")
                ended = await service.end(1, session_id)
                self.assertEqual(ended["id"], session_id)
                self.assertIsNone(await service.end(1, session_id))
                self.assertFalse(await service.validate_relay(session_id, 1, 2))
                restart_session = await service.start_direct(1, 2)
                self.assertEqual(service.close_active_on_restart(), 1)
                self.assertIsNone(service.active_for(1))
                return session_id, restart_session

            session_id, restart_session = asyncio.run(scenario())
            db = connect(path)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reports WHERE session_id=?", (session_id,)).fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT status FROM chat_sessions WHERE id=?", (session_id,)).fetchone()[0], "ended")
            self.assertEqual(db.execute("SELECT status FROM chat_sessions WHERE id=?", (restart_session,)).fetchone()[0], "ended")
            self.assertEqual(db.execute("SELECT coins FROM users WHERE user_id=1").fetchone()[0], 8)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM chats_done").fetchone()[0], 4)
            db.close()
            self.assertTrue(service.eligible(1, 2))

    def test_chat_eligibility_rejects_self_inactive_private_and_blocked_users(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "eligible.sqlite3"
            migrate(path)
            db = connect(path)
            db.executemany(
                "INSERT INTO users(user_id,code,gender,age,province,city,profile_complete) VALUES(?,?,?,20,'x','y',1)",
                ((1, "User1", "female"), (2, "User2", "male")),
            )
            db.executemany("INSERT INTO user_preferences(user_id) VALUES(?)", ((1,), (2,)))
            db.commit()
            db.close()
            service = ChatService(lambda: connect(path), None)
            self.assertFalse(service.eligible(1, 1))
            self.assertTrue(service.eligible(1, 2))
            service.set_profile_visible(2, False)
            self.assertFalse(service.eligible(1, 2))
            service.set_profile_visible(2, True)
            service.set_account_active(2, False)
            self.assertFalse(service.eligible(1, 2))
            service.set_account_active(2, True)
            asyncio.run(service.block(1, 2))
            self.assertFalse(service.eligible(1, 2))

    def test_matchmaking_concurrent_pairing_and_stale_queue_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "match.sqlite3"
            migrate(path)
            db = connect(path)
            db.executemany(
                "INSERT INTO users(user_id,code,gender,age,province,city,profile_complete) VALUES(?,?,?,20,'x','y',1)",
                ((1, "User1", "female"), (2, "User2", "male")),
            )
            db.executemany("INSERT INTO user_preferences(user_id) VALUES(?)", ((1,), (2,)))
            db.commit()
            db.close()
            from app.redis_store import RuntimeStore

            store = RuntimeStore(FakeRedis())
            service = ChatService(lambda: connect(path), store)

            async def scenario():
                await service.queue_user(1, {"kind": "random"})
                await service.queue_user(2, {"kind": "random"})
                self.assertIsNone(await store.pair_searches(1, 1))
                results = await asyncio.gather(service.pair(1, 2), service.pair(2, 1), return_exceptions=True)
                sessions = [item for item in results if isinstance(item, str)]
                self.assertEqual(len(sessions), 1)
                await service.end(1, sessions[0])
                await store.enqueue_search(999, {"kind": "random"})
                await service.queue_user(1, {"kind": "random"})
                self.assertIsNone(await store.client.get("chatjoo:search:999"))
                return sessions[0]

            session_id = asyncio.run(scenario())
            db = connect(path)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM chat_sessions WHERE id=?", (session_id,)).fetchone()[0], 1)
            db.close()

    def test_relay_copies_private_messages_and_fails_closed(self):
        from telegram.error import Forbidden, TelegramError

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "relay.sqlite3"
            migrate(path)
            db = connect(path)
            db.executemany(
                "INSERT INTO users(user_id,code,gender,age,province,city,profile_complete) VALUES(?,?,?,20,'x','y',1)",
                ((1, "User1", "female"), (2, "User2", "male")),
            )
            db.executemany("INSERT INTO user_preferences(user_id) VALUES(?)", ((1,), (2,)))
            db.commit()
            db.close()
            from app.redis_store import RuntimeStore

            store = RuntimeStore(FakeRedis())
            service = ChatService(lambda: connect(path), store)

            class FakeBot:
                def __init__(self):
                    self.calls = []
                    self.fail = False
                    self.forbidden = False

                async def copy_message(self, **kwargs):
                    self.calls.append(kwargs)
                    if self.forbidden:
                        raise Forbidden("recipient unavailable")
                    if self.fail:
                        raise TelegramError("internal transport detail")
                    return SimpleNamespace(message_id=555)

            async def scenario():
                session_id = await service.start_direct(1, 2)
                bot = FakeBot()
                text = SimpleNamespace(from_user=SimpleNamespace(id=1), chat_id=1, message_id=10,
                                       text="hello", photo=None, video=None, voice=None, sticker=None,
                                       document=None, audio=None, animation=None, video_note=None)
                self.assertTrue(await service.relay(bot, text, 1))
                self.assertEqual(bot.calls[0]["chat_id"], 2)
                self.assertTrue(bot.calls[0]["protect_content"])
                media = SimpleNamespace(**{**text.__dict__, "text": None, "photo": [object()], "message_id": 11})
                self.assertTrue(await service.relay(bot, media, 1))
                unauthorized = SimpleNamespace(**{**text.__dict__, "chat_id": 77})
                self.assertFalse(await service.relay(bot, unauthorized, 1))
                bot.fail = True
                self.assertFalse(await service.relay(bot, text, 1))
                self.assertTrue(await service.validate_relay(session_id, 1, 2))
                self.assertFalse(await service.validate_relay(session_id, 3, 2))
                bot.fail = False
                bot.forbidden = True
                self.assertFalse(await service.relay(bot, text, 1))
                self.assertFalse(await service.validate_relay(session_id, 1, 2))
                return session_id

            session_id = asyncio.run(scenario())
            db = connect(path)
            rows = db.execute("SELECT session_id FROM relay WHERE session_id=?", (session_id,)).fetchall()
            self.assertEqual(len(rows), 2)
            db.close()

    def test_payment_events_are_provider_scoped_and_conflicts_are_rejected(self):
        from fastapi import HTTPException
        from app.api import PaymentEvent, payment_event

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "payments.sqlite3"
            migrate(path)
            db = connect(path)
            UserRepository(db).create(8101, "Pay01", "Payment", "payer")
            db.commit()
            first = PaymentEvent(provider="provider-a", provider_txn_id="same-id", user_id=8101,
                                 amount=500, currency="IRR", product_code="coins", status="confirmed")
            created = payment_event(first, db)
            self.assertEqual(created["status"], "confirmed")
            self.assertEqual(payment_event(first, db), {"status": "already_processed"})
            with self.assertRaises(HTTPException) as error:
                payment_event(first.model_copy(update={"amount": 900}), db)
            self.assertEqual(error.exception.status_code, 409)
            other_provider = payment_event(first.model_copy(update={"provider": "provider-b"}), db)
            self.assertNotEqual(created["payment_id"], other_provider["payment_id"])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM payment_orders").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM payment_events").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM payment_fulfillments").fetchone()[0], 0)
            db.close()

    def test_bot_user_and_setting_are_visible_through_admin_api(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "shared.sqlite3"
            migrate(path)
            import bot
            from app.api import app, db_session
            from app.security import require_admin
            from fastapi.testclient import TestClient

            original_path = bot.DB_PATH
            bot.DB_PATH = str(path)

            def override_database():
                connection = connect(path)
                try:
                    yield connection
                finally:
                    connection.close()

            app.dependency_overrides.clear()
            self.assertEqual(TestClient(app).get("/admin/reports").status_code, 401)
            app.dependency_overrides[db_session] = override_database
            app.dependency_overrides[require_admin] = lambda: "test-admin"
            try:
                bot.create_user(991001, "Integration", "integration_user")
                bot.add_coins(991001, 9)
                client = TestClient(app)
                response = client.get("/admin/users", headers={"Authorization": "Bearer test-admin"})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()[0]["user_id"], 991001)
                self.assertEqual(response.json()[0]["coins"], 9)
                updated = client.put("/admin/settings/search_cost", json={"value": "7"})
                self.assertEqual(updated.status_code, 200)
                self.assertEqual(bot.get_setting("search_cost"), "7")
            finally:
                bot.DB_PATH = original_path
                app.dependency_overrides.clear()

    def test_authenticated_admin_can_read_reports_blocks_and_chat_metadata(self):
        from fastapi.testclient import TestClient
        from app.api import app, db_session
        from app.security import require_admin

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "admin-safety.sqlite3"
            migrate(path)
            db = connect(path)
            db.executemany(
                "INSERT INTO users(user_id,code,gender,age,province,city,profile_complete) VALUES(?,?,?,20,'x','y',1)",
                ((1, "Admin1", "female"), (2, "Admin2", "male")),
            )
            db.executemany("INSERT INTO user_preferences(user_id) VALUES(?)", ((1,), (2,)))
            db.commit()
            db.close()
            service = ChatService(lambda: connect(path), None)
            session_id = "11111111-1111-4111-8111-111111111111"
            from app.repositories.chat_sessions import ChatSessionRepository

            db = connect(path)
            ChatSessionRepository(db).create(session_id, 1, 2)
            db.close()
            service.report(1, 2, session_id, "abusive behavior")
            asyncio.run(service.block(1, 2))

            def override_database():
                connection = connect(path)
                try:
                    yield connection
                finally:
                    connection.close()

            app.dependency_overrides[db_session] = override_database
            app.dependency_overrides[require_admin] = lambda: "admin"
            try:
                client = TestClient(app)
                self.assertEqual(client.get("/admin/reports").json()[0]["session_id"], session_id)
                self.assertEqual(client.get("/admin/blocks").json()[0]["target_id"], 2)
                self.assertEqual(client.get("/admin/chats").json()[0]["id"], session_id)
                decision = client.put(f"/admin/reports/1", json={"status": "actioned", "detail": "reviewed"})
                self.assertEqual(decision.status_code, 200)
                audit = client.get("/admin/audit")
                self.assertEqual(audit.status_code, 200)
                self.assertEqual(audit.json()[0]["action"], "report_decided")
            finally:
                app.dependency_overrides.clear()


class FakeRedis:
    def __init__(self):
        self.values = {}
        self.expiries = {}
        self.sorted = {}
        self.counters = {}

    async def set(self, key, value, ex=None, nx=False):
        if nx and key in self.values:
            return None
        self.values[key] = str(value)
        if ex:
            self.expiries[key] = ex
        return True

    async def get(self, key):
        return self.values.get(key)

    async def exists(self, key):
        return int(key in self.values)

    async def delete(self, *keys):
        count = 0
        for key in keys:
            count += key in self.values
            self.values.pop(key, None)
        return count

    async def zremrangebyscore(self, key, low, high):
        entries = self.sorted.setdefault(key, {})
        expired = [member for member, score in entries.items() if score <= float(high)]
        for member in expired:
            entries.pop(member, None)
        return len(expired)

    async def zrange(self, key, start, stop):
        entries = sorted(self.sorted.get(key, {}).items(), key=lambda item: item[1])
        end = None if stop == -1 else stop + 1
        return [member for member, _ in entries[start:end]]

    async def zrem(self, key, *members):
        target = self.sorted.setdefault(key, {})
        return sum(target.pop(str(member), None) is not None for member in members)

    async def lpush(self, key, value):
        return 1

    async def expire(self, key, ttl):
        self.expiries[key] = ttl
        return 1

    async def ping(self):
        return True

    async def aclose(self):
        return None

    async def scan_iter(self, match):
        for key in list(self.values):
            if key.startswith(match.replace("*", "")):
                yield key

    def pipeline(self, transaction=True):
        return FakePipeline(self)

    async def eval(self, script, numkeys, *args):
        keys, argv = list(args[:numkeys]), list(args[numkeys:])
        if "INCR" in script:
            count = self.counters.get(keys[0], 0) + 1
            self.counters[keys[0]] = count
            return count
        if "redis.call('GET', KEYS[1]) == ARGV[1]" in script and "local removed = 0" not in script:
            if self.values.get(keys[0]) == argv[0]:
                self.values.pop(keys[0], None)
                return 1
            return 0
        if "local removed = 0" in script:
            removed = 0
            for key in keys[:2]:
                if self.values.get(key) == argv[0]:
                    removed += self.values.pop(key) is not None
            removed += self.values.pop(keys[2], None) is not None
            return int(removed)
        if "for i=2,#KEYS do redis.call('ZREM'" in script:
            removed = self.values.pop(keys[0], None) is not None
            for key in keys[1:]:
                self.sorted.get(key, {}).pop(str(argv[0]), None)
            return int(removed)
        if "redis.call('EXPIRE', KEYS[1], ARGV[2])" in script:
            if any(self.values.get(keys[i]) != argv[0] for i in (0, 1)) or keys[2] not in self.values:
                return 0
            for key in keys:
                self.expiries[key] = int(argv[1])
            return 1
        if "if redis.call('EXISTS', KEYS[1]) == 1 then return 0 end" in script:
            if keys[0] in self.values:
                return 0
            self.values[keys[1]] = argv[0]
            self.sorted.setdefault(keys[2], {})[argv[3]] = float(argv[2])
            self.sorted.setdefault(keys[3], {})[argv[3]] = float(argv[2])
            return 1
        if "redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[4])" in script:
            if keys[0] in self.values or keys[1] in self.values:
                return 0
            if argv[2] == "1" and (keys[2] not in self.values or keys[3] not in self.values):
                return 0
            self.values[keys[0]] = argv[0]
            self.values[keys[1]] = argv[0]
            self.values[keys[4]] = argv[1]
            if argv[2] == "1":
                for index, uid in ((2, argv[4]), (3, argv[5])):
                    criteria = json.loads(self.values.pop(keys[index]))
                    self.sorted.get(keys[5], {}).pop(str(uid), None)
                    self.sorted.get(f"chatjoo:queue:{criteria['kind']}", {}).pop(str(uid), None)
            return 1
        return 0


class FakePipeline:
    def __init__(self, redis):
        self.redis = redis
        self.calls = []

    def delete(self, *args):
        self.calls.append(("delete", args))

    def zrem(self, *args):
        self.calls.append(("zrem", args))

    def lpush(self, *args):
        self.calls.append(("lpush", args))

    def expire(self, *args):
        self.calls.append(("expire", args))

    async def execute(self):
        results = []
        for method, args in self.calls:
            results.append(await getattr(self.redis, method)(*args))
        return results


class RedisPrimitiveTests(unittest.TestCase):
    def setUp(self):
        from app.redis_store import RuntimeStore

        self.redis = FakeRedis()
        self.store = RuntimeStore(self.redis)

    def test_presence_search_atomic_pair_and_cleanup(self):
        async def scenario():
            await self.store.touch_presence(1, ttl=45)
            self.assertTrue(await self.store.is_online(1))
            await self.store.enqueue_search(1, {"kind": "random"})
            await self.store.enqueue_search(2, {"kind": "random"})
            session = await self.store.pair_searches(1, 2)
            self.assertIsNotNone(session)
            self.assertEqual(await self.store.active_session(1, 2), session)
            self.assertIsNone(await self.store.pair_searches(1, 3))
            self.assertTrue(await self.store.end_chat(1, 2, session))
            self.assertFalse(await self.store.end_chat(1, 2, session))
        asyncio.run(scenario())

    def test_lock_ownership_cache_and_rate_limit(self):
        async def scenario():
            token = await self.store.acquire_lock("resource")
            self.assertIsNotNone(token)
            self.assertFalse(await self.store.release_lock("resource", "other-owner"))
            self.assertTrue(await self.store.release_lock("resource", token))
            await self.store.cache_set("profile:1", "cached", ttl=5)
            self.assertEqual(await self.store.cache_get("profile:1"), "cached")
            self.assertTrue(await self.store.cache_invalidate("profile:1"))
            await self.store.enqueue_broadcast(42)
            self.assertEqual(self.redis.expiries["chatjoo:queue:broadcast:jobs"], 604800)
            self.assertTrue(await self.store.allow_rate(1, "search", 1, 60))
            self.assertFalse(await self.store.allow_rate(1, "search", 1, 60))
        asyncio.run(scenario())

    def test_restart_clears_chat_pair_but_keeps_other_runtime_data(self):
        async def scenario():
            self.redis.values["chatjoo:pair:1"] = "session-x"
            self.redis.values["chatjoo:pair:2"] = "session-x"
            self.redis.values["chatjoo:session:session-x"] = "[1,2]"
            self.redis.values["chatjoo:presence:3"] = "1"
            self.assertEqual(await self.store.clear_active_chats(), 3)
            self.assertIsNone(await self.redis.get("chatjoo:pair:1"))
            self.assertTrue(await self.store.is_online(3))
        asyncio.run(scenario())

    def test_redis_failure_does_not_change_sqlite_records(self):
        from app.redis_store import RuntimeStore

        class UnavailableRedis(FakeRedis):
            async def set(self, *args, **kwargs):
                raise ConnectionError("redis unavailable")

        async def scenario():
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "redis-failure.sqlite3"
                migrate(path)
                db = connect(path)
                UserRepository(db).create(9101, "Safe1", "Safe", "user")
                db.commit()
                db.close()
                with self.assertRaises(ConnectionError):
                    await RuntimeStore(UnavailableRedis()).touch_presence(9101)
                db = connect(path)
                self.assertEqual(db.execute("SELECT user_id FROM users").fetchone()[0], 9101)
                db.close()
        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
