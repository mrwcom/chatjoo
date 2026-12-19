import logging
import json
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from .config import settings
from .database import connect, transaction
from .redis_store import RuntimeStore
from .repositories.settings import SettingsRepository
from .repositories.users import UserRepository
from .security import require_admin, require_payment_secret

log = logging.getLogger(__name__)
store: RuntimeStore | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global store
    candidate = None
    try:
        candidate = RuntimeStore.from_url()
        await candidate.ping()
        store = candidate
    except Exception:
        log.exception("Redis unavailable; API will use durable SQLite operations only")
        store = None
        if candidate:
            try:
                await candidate.close()
            except Exception:
                log.exception("Failed to close unavailable Redis client")
    try:
        yield
    finally:
        if store:
            await store.close()
            store = None


app = FastAPI(title="Chatjoo Admin API", version="2.0.0", docs_url="/docs", lifespan=lifespan)


def db_session():
    connection = connect()
    try:
        yield connection
    finally:
        if connection.in_transaction:
            connection.rollback()
        connection.close()


class SettingInput(BaseModel):
    value: str = Field(max_length=4000)


class PhotoDecision(BaseModel):
    decision: Literal["approved", "rejected"]
    note: str = Field(default="", max_length=500)


class BroadcastInput(BaseModel):
    source_chat_id: int
    source_message_id: int
    mode: Literal["copy", "forward"] = "copy"


class PaymentEvent(BaseModel):
    provider: str = Field(min_length=1, max_length=32)
    provider_txn_id: str = Field(min_length=1, max_length=160)
    user_id: int
    amount: int = Field(gt=0)
    currency: str = Field(default="IRR", min_length=1, max_length=8)
    product_code: str = Field(default="", max_length=80)
    status: Literal["confirmed", "failed"]


class ChatAccessInput(BaseModel):
    chat_id: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=3, max_length=500)
    access_mode: Literal["reported", "mutual_consent"]
    granted_by: int | None = None


async def require_admin_request(token: str = Depends(require_admin)):
    if store:
        try:
            if not await store.allow_rate(settings.admin_actor_id, "admin_api", 120, 60):
                raise HTTPException(429, "Rate limit exceeded")
        except HTTPException:
            raise
        except Exception:
            log.exception("Redis rate limiting unavailable; allowing authenticated admin request")
    return token


async def require_payment_request(_: None = Depends(require_payment_secret)):
    if store:
        try:
            if not await store.allow_rate("payment", "internal_api", 120, 60):
                raise HTTPException(429, "Rate limit exceeded")
        except HTTPException:
            raise
        except Exception:
            log.exception("Redis rate limiting unavailable; allowing authenticated payment request")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/admin/overview", dependencies=[Depends(require_admin_request)])
def overview(db=Depends(db_session)):
    count = lambda table, where="1=1": db.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}").fetchone()[0]
    return {
        "users": count("users"),
        "blocked_users": count("users", "is_blocked=1"),
        "pending_photos": count("photo_reviews", "status='pending'"),
        "confirmed_payments": count("payment_orders", "status='confirmed'"),
        "queued_broadcasts": count("broadcast_jobs", "status='queued'"),
    }


@app.get("/admin/users", dependencies=[Depends(require_admin_request)])
def users(q: str = "", limit: int = 50, db=Depends(db_session)):
    rows = UserRepository(db).list(q, limit)
    return [
        {
            "user_id": row["user_id"], "username": row["username"],
            "display_name": row["display_name"] or row["first_name"], "gender": row["gender"],
            "age": row["age"], "city": row["city"], "coins": row["coins"],
            "is_active": bool(row["is_active"]), "is_blocked": bool(row["is_blocked"]), "photo_status": row["photo_status"],
        }
        for row in rows
    ]


@app.put("/admin/users/{user_id}/status", dependencies=[Depends(require_admin_request)])
def set_user_status(user_id: int, active: bool, db=Depends(db_session)):
    with transaction(db):
        result = db.execute("UPDATE users SET is_active=? WHERE user_id=?", (int(active), user_id))
        if result.rowcount != 1:
            raise HTTPException(404, "User not found")
        db.execute("INSERT INTO admin_audit(admin_id,action,target,detail) VALUES(?,?,?,?)",
                   (settings.admin_actor_id, "user_status_changed", str(user_id), "active" if active else "inactive"))
    return {"user_id": user_id, "is_active": active}


@app.get("/admin/blocks", dependencies=[Depends(require_admin_request)])
def blocks(limit: int = 100, db=Depends(db_session)):
    rows = db.execute(
        "SELECT owner_id,target_id,created_at FROM blocks ORDER BY created_at DESC LIMIT ?",
        (max(1, min(limit, 500)),),
    ).fetchall()
    return [dict(row) for row in rows]


@app.get("/admin/reports", dependencies=[Depends(require_admin_request)])
def reports(status: Literal["pending", "reviewed", "dismissed", "actioned"] | None = "pending",
            limit: int = 100, db=Depends(db_session)):
    if status:
        rows = db.execute(
            "SELECT id,reporter_id,reported_user_id,session_id,reason,status,created_at,reviewed_at,reviewer_id "
            "FROM reports WHERE status=? ORDER BY created_at LIMIT ?", (status, max(1, min(limit, 500)))
        ).fetchall()
    else:
        rows = db.execute(
            "SELECT id,reporter_id,reported_user_id,session_id,reason,status,created_at,reviewed_at,reviewer_id "
            "FROM reports ORDER BY created_at LIMIT ?", (max(1, min(limit, 500)),)
        ).fetchall()
    return [dict(row) for row in rows]


class ReportDecision(BaseModel):
    status: Literal["reviewed", "dismissed", "actioned"]
    detail: str = Field(default="", max_length=500)


@app.put("/admin/reports/{report_id}", dependencies=[Depends(require_admin_request)])
def decide_report(report_id: int, payload: ReportDecision, db=Depends(db_session)):
    now = int(datetime.now(timezone.utc).timestamp())
    with transaction(db):
        result = db.execute(
            "UPDATE reports SET status=?,reviewed_at=?,reviewer_id=? WHERE id=? AND status='pending'",
            (payload.status, now, settings.admin_actor_id, report_id),
        )
        if result.rowcount != 1:
            raise HTTPException(404, "Pending report not found")
        db.execute("INSERT INTO admin_audit(admin_id,action,target,detail) VALUES(?,?,?,?)",
                   (settings.admin_actor_id, "report_decided", str(report_id), payload.detail))
    return {"id": report_id, "status": payload.status}


@app.get("/admin/chats", dependencies=[Depends(require_admin_request)])
def chat_sessions(status: Literal["active", "ended"] | None = None, limit: int = 100, db=Depends(db_session)):
    query = "SELECT id,user_a,user_b,status,started_at,ended_at FROM chat_sessions"
    params: tuple = ()
    if status:
        query += " WHERE status=?"
        params = (status,)
    query += " ORDER BY started_at DESC LIMIT ?"
    rows = db.execute(query, (*params, max(1, min(limit, 500)))).fetchall()
    return [dict(row) for row in rows]


@app.get("/admin/audit", dependencies=[Depends(require_admin_request)])
def admin_audit(limit: int = 100, db=Depends(db_session)):
    rows = db.execute(
        "SELECT id,admin_id,action,target,detail,created_at FROM admin_audit ORDER BY created_at DESC,id DESC LIMIT ?",
        (max(1, min(limit, 500)),),
    ).fetchall()
    return [dict(row) for row in rows]


@app.put("/admin/settings/{key}", dependencies=[Depends(require_admin_request)])
def set_setting(key: str, payload: SettingInput, db=Depends(db_session)):
    if not key.replace("_", "").isalnum() or len(key) > 100:
        raise HTTPException(400, "Invalid setting key")
    with transaction(db):
        SettingsRepository(db).set(key, payload.value)
    return {"key": key, "value": payload.value}


@app.get("/admin/settings", dependencies=[Depends(require_admin_request)])
def get_settings(db=Depends(db_session)):
    return SettingsRepository(db).all()


@app.get("/admin/photos/pending", dependencies=[Depends(require_admin_request)])
def pending_photos(db=Depends(db_session)):
    rows = db.execute(
        "SELECT id,user_id,file_id,created_at FROM photo_reviews WHERE status='pending' ORDER BY created_at LIMIT 200"
    ).fetchall()
    return [dict(row) for row in rows]


@app.post("/admin/photos/{review_id}/decision", dependencies=[Depends(require_admin_request)])
def decide_photo(review_id: int, payload: PhotoDecision, db=Depends(db_session)):
    admin_id = settings.admin_actor_id
    with transaction(db):
        photo = db.execute("SELECT * FROM photo_reviews WHERE id=? AND status='pending'", (review_id,)).fetchone()
        if not photo:
            raise HTTPException(404, "Pending review not found")
        now = int(datetime.now(timezone.utc).timestamp())
        result = db.execute(
            "UPDATE photo_reviews SET status=?,reviewer_id=?,review_note=?,reviewed_at=? "
            "WHERE id=? AND status='pending'",
            (payload.decision, admin_id, payload.note, now, review_id),
        )
        if result.rowcount != 1:
            raise HTTPException(409, "Photo review was already decided")
        if payload.decision == "approved":
            db.execute("UPDATE users SET photo_file_id=?,photo_status='approved' WHERE user_id=?", (photo["file_id"], photo["user_id"]))
        else:
            db.execute("UPDATE users SET photo_status='rejected' WHERE user_id=?", (photo["user_id"],))
        db.execute(
            "INSERT INTO admin_audit(admin_id,action,target,detail) VALUES(?,?,?,?)",
            (admin_id, f"photo_{payload.decision}", str(photo["user_id"]), payload.note),
        )
    return {"status": payload.decision, "user_id": photo["user_id"]}


@app.post("/internal/payments/event", dependencies=[Depends(require_payment_request)])
def payment_event(payload: PaymentEvent, db=Depends(db_session)):
    idempotency_key = json.dumps([payload.provider, payload.provider_txn_id], separators=(",", ":"))
    with transaction(db):
        existing = db.execute("SELECT * FROM payment_orders WHERE idempotency_key=?", (idempotency_key,)).fetchone()
        if existing:
            identity = (existing["provider"], existing["user_id"], existing["amount"], existing["currency"], existing["product_code"])
            incoming = (payload.provider, payload.user_id, payload.amount, payload.currency, payload.product_code)
            if identity != incoming:
                raise HTTPException(409, "Payment event conflicts with the recorded transaction")
            event_exists = db.execute(
                "SELECT 1 FROM payment_events WHERE provider=? AND provider_event_id=?",
                (payload.provider, payload.provider_txn_id),
            ).fetchone()
            if event_exists:
                return {"status": "already_processed"}
            if existing["status"] != "pending":
                raise HTTPException(409, "Payment is in a terminal state")
            db.execute("UPDATE payment_orders SET status=?,updated_at=? WHERE id=? AND status='pending'",
                       (payload.status, int(datetime.now(timezone.utc).timestamp()), existing["id"]))
            order_id = existing["id"]
        else:
            order_id = str(uuid.uuid4())
            db.execute(
                "INSERT INTO payment_orders(id,user_id,provider,product_code,amount,currency,status,idempotency_key) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (order_id, payload.user_id, payload.provider, payload.product_code, payload.amount,
                 payload.currency, payload.status, idempotency_key),
            )
        db.execute(
            "INSERT INTO payment_events(order_id,provider,provider_event_id,payload) VALUES(?,?,?,?)",
            (order_id, payload.provider, payload.provider_txn_id,
             json.dumps(payload.model_dump(), sort_keys=True, separators=(",", ":"))),
        )
    return {"status": payload.status, "payment_id": order_id}


@app.get("/admin/payments", dependencies=[Depends(require_admin_request)])
def payments(limit: int = 100, db=Depends(db_session)):
    rows = db.execute(
        "SELECT id,user_id,provider,amount,currency,status,product_code,created_at "
        "FROM payment_orders ORDER BY created_at DESC LIMIT ?", (max(1, min(limit, 500)),)
    ).fetchall()
    results = []
    for row in rows:
        event = db.execute("SELECT provider_event_id FROM payment_events WHERE order_id=? ORDER BY id DESC LIMIT 1", (row["id"],)).fetchone()
        results.append({**dict(row), "transaction": event["provider_event_id"] if event else None, "product": row["product_code"]})
    return results


@app.post("/admin/broadcasts", dependencies=[Depends(require_admin_request)])
async def create_broadcast(payload: BroadcastInput, db=Depends(db_session)):
    admin_id = settings.admin_actor_id
    with transaction(db):
        db.execute(
            "INSERT INTO broadcast_jobs(admin_id,source_chat_id,source_message_id,mode) VALUES(?,?,?,?)",
            (admin_id, payload.source_chat_id, payload.source_message_id, payload.mode),
        )
        job_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        db.execute("INSERT INTO admin_audit(admin_id,action,target,detail) VALUES(?,?,?,?)",
                   (admin_id, "broadcast_queued", str(job_id), payload.mode))
    if store:
        try:
            await store.enqueue_broadcast(job_id)
        except Exception:
            log.exception("Broadcast %s is persisted in SQLite but Redis notification failed", job_id)
    return {"job_id": job_id, "status": "queued"}


@app.post("/admin/chats/access", dependencies=[Depends(require_admin_request)])
def grant_chat_access(payload: ChatAccessInput, db=Depends(db_session)):
    admin_id = settings.admin_actor_id
    if payload.access_mode == "mutual_consent" and not payload.granted_by:
        raise HTTPException(400, "Mutual consent evidence is required")
    with transaction(db):
        db.execute(
            "INSERT INTO chat_audit(chat_id,requester_id,reason,access_mode,granted_by) VALUES(?,?,?,?,?)",
            (payload.chat_id, admin_id, payload.reason, payload.access_mode, payload.granted_by),
        )
        audit_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        db.execute("INSERT INTO admin_audit(admin_id,action,target,detail) VALUES(?,?,?,?)",
                   (admin_id, "chat_access_recorded", payload.chat_id, payload.access_mode))
    return {"id": audit_id, "access_mode": payload.access_mode}


@app.get("/admin/chats/access", dependencies=[Depends(require_admin_request)])
def chat_access(db=Depends(db_session)):
    rows = db.execute(
        "SELECT id,chat_id,requester_id,reason,access_mode,granted_by FROM chat_audit ORDER BY created_at DESC LIMIT 200"
    ).fetchall()
    return [dict(row) for row in rows]
