import secrets
import sqlite3
import string
import time

from ..database import transaction
from ..repositories.users import UserRepository


class UserService:
    def __init__(self, connection_factory, code_factory=None):
        self.connection_factory = connection_factory
        self.code_factory = code_factory or (lambda: "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(5)))

    def register_or_refresh(self, user_id: int, first_name: str, username: str | None, inviter_id: int = 0) -> tuple[dict, bool]:
        connection = self.connection_factory()
        try:
            with transaction(connection):
                repository = UserRepository(connection)
                existing = repository.get(user_id)
                if existing:
                    repository.update(user_id, first_name=(first_name or "")[:64], username=(username or "")[:64], last_seen=int(time.time()))
                    created = False
                else:
                    inviter = connection.execute("SELECT 1 FROM users WHERE user_id=?", (inviter_id,)).fetchone() if inviter_id and inviter_id != user_id else None
                    for _ in range(10):
                        code = self.code_factory()
                        if connection.execute("SELECT 1 FROM users WHERE code=?", (code,)).fetchone():
                            continue
                        try:
                            repository.create(user_id, code, (first_name or "")[:64], (username or "")[:64], inviter_id if inviter else 0)
                        except sqlite3.IntegrityError:
                            continue
                        inserted = repository.get(user_id)
                        if not inserted:
                            continue
                        created = inserted["code"] == code
                        if created:
                            break
                        # Another update inserted this Telegram identity during the race.
                        repository.update(user_id, first_name=(first_name or "")[:64], username=(username or "")[:64], last_seen=int(time.time()))
                        created = False
                        break
                    else:
                        raise RuntimeError("Unable to allocate a unique public profile code")
                    if created and inviter:
                        connection.execute("UPDATE users SET coins=coins+?,invite_count=invite_count+1 WHERE user_id=?", (20, inviter_id))
                        connection.execute(
                            "INSERT INTO coin_transactions(user_id,amount,reason,idempotency_key) VALUES(?,?,?,?)",
                            (inviter_id, 20, "referral_entry", f"referral-entry:{user_id}"),
                        )
                        connection.execute("UPDATE users SET referral_entry_paid=1 WHERE user_id=?", (user_id,))
                        connection.execute(
                            "INSERT OR IGNORE INTO referrals(inviter_id,invitee_id,entry_rewarded) VALUES(?,?,1)",
                            (inviter_id, user_id),
                        )
                row = repository.get(user_id)
                connection.execute("INSERT INTO user_preferences(user_id) VALUES(?) ON CONFLICT(user_id) DO NOTHING", (user_id,))
                return dict(row), created
        finally:
            connection.close()

    def complete_profile(self, user_id: int, profile_bonus: int, referral_bonus: int) -> tuple[bool, int, int | None]:
        connection = self.connection_factory()
        try:
            with transaction(connection):
                row = UserRepository(connection).get(user_id)
                if not row or row["gender"] not in {"male", "female"} or not 9 <= row["age"] <= 99 or not row["province"] or not row["city"]:
                    return False, int(row["coins"]) if row else 0, None
                if row["profile_complete"]:
                    return False, int(row["coins"]), None
                connection.execute("UPDATE users SET profile_complete=1 WHERE user_id=? AND profile_complete=0", (user_id,))
                connection.execute("UPDATE users SET coins=coins+? WHERE user_id=?", (profile_bonus, user_id))
                connection.execute(
                    "INSERT INTO coin_transactions(user_id,amount,reason,idempotency_key) VALUES(?,?,?,?)",
                    (user_id, profile_bonus, "profile_completion", f"profile-complete:{user_id}"),
                )
                inviter_id = row["inviter_id"] or None
                if inviter_id and not row["referral_complete_paid"]:
                    inviter = connection.execute("SELECT user_id FROM users WHERE user_id=?", (inviter_id,)).fetchone()
                    if inviter:
                        connection.execute("UPDATE users SET coins=coins+? WHERE user_id=?", (referral_bonus, inviter_id))
                        connection.execute(
                            "INSERT INTO coin_transactions(user_id,amount,reason,idempotency_key) VALUES(?,?,?,?)",
                            (inviter_id, referral_bonus, "referral_completion", f"referral-complete:{user_id}"),
                        )
                        connection.execute("UPDATE users SET referral_complete_paid=1 WHERE user_id=?", (user_id,))
                        connection.execute(
                            "UPDATE referrals SET completion_rewarded=1 WHERE invitee_id=? AND inviter_id=?",
                            (user_id, inviter_id),
                        )
                    else:
                        inviter_id = None
                balance = connection.execute("SELECT coins FROM users WHERE user_id=?", (user_id,)).fetchone()[0]
                return True, int(balance), inviter_id
        finally:
            connection.close()


def validate_profile_update(fields: dict) -> dict:
    allowed = {"first_name", "gender", "age", "province", "city", "lat", "lon"}
    if not fields or fields.keys() - allowed:
        raise ValueError("Unsupported profile fields")
    result = dict(fields)
    if "first_name" in result:
        name = str(result["first_name"]).strip()
        if not name or len(name) > 64:
            raise ValueError("Name must contain 1 to 64 characters")
        result["first_name"] = name
    if "gender" in result and result["gender"] not in {"male", "female"}:
        raise ValueError("Gender must be male or female")
    if "age" in result and (not isinstance(result["age"], int) or not 9 <= result["age"] <= 99):
        raise ValueError("Age must be between 9 and 99")
    if "lat" in result and result["lat"] is not None and not -90 <= float(result["lat"]) <= 90:
        raise ValueError("Latitude is out of range")
    if "lon" in result and result["lon"] is not None and not -180 <= float(result["lon"]) <= 180:
        raise ValueError("Longitude is out of range")
    return result
