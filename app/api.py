from datetime import datetime, timezone
from contextlib import asynccontextmanager
from typing import Literal
from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from .config import settings
from .db import SessionLocal, init_schema
from .models import User, BotSetting, PhotoReview, Payment, BroadcastJob, ChatAudit, AdminAudit
from .redis_store import RuntimeStore
from .security import require_admin, require_payment_secret

store: RuntimeStore | None = None

@asynccontextmanager
async def lifespan(app: FastAPI):
    global store
    if settings.app_env != "production": init_schema()
    store = RuntimeStore.from_url()
    try:
        yield
    finally:
        if store: await store.close()

app = FastAPI(title="Anonymous Chat Bot Admin API", version="1.0.0", docs_url="/docs", lifespan=lifespan)

def db_session():
    db = SessionLocal()
    try: yield db
    finally: db.close()

class SettingInput(BaseModel): value: str = Field(max_length=4000)
class PhotoDecision(BaseModel): decision: Literal["approved", "rejected"]; note: str = Field(default="", max_length=500)
class BroadcastInput(BaseModel): source_chat_id: int; source_message_id: int; mode: Literal["copy", "forward"] = "copy"
class PaymentEvent(BaseModel): provider: str = Field(max_length=32); provider_txn_id: str = Field(min_length=1, max_length=160); user_id: int; amount: int = Field(gt=0); currency: str = "IRR"; product_code: str = ""; status: Literal["confirmed", "failed"]
class ChatAccessInput(BaseModel): chat_id: str = Field(min_length=1, max_length=100); reason: str = Field(min_length=3, max_length=500); access_mode: Literal["reported", "mutual_consent"]; granted_by: int | None = None

@app.get("/health")
def health(): return {"status":"ok"}

@app.get("/admin/overview", dependencies=[Depends(require_admin)])
def overview(db: Session = Depends(db_session)):
    return {"users": db.scalar(select(func.count()).select_from(User)) or 0,
            "blocked_users": db.scalar(select(func.count()).select_from(User).where(User.is_blocked.is_(True))) or 0,
            "pending_photos": db.scalar(select(func.count()).select_from(PhotoReview).where(PhotoReview.status=="pending")) or 0,
            "confirmed_payments": db.scalar(select(func.count()).select_from(Payment).where(Payment.status=="confirmed")) or 0,
            "queued_broadcasts": db.scalar(select(func.count()).select_from(BroadcastJob).where(BroadcastJob.status=="queued")) or 0}

@app.get("/admin/users", dependencies=[Depends(require_admin)])
def users(q: str = "", limit: int = 50, db: Session = Depends(db_session)):
    limit = max(1, min(limit, 200))
    stmt = select(User).order_by(User.created_at.desc()).limit(limit)
    if q.isdigit(): stmt = select(User).where(User.user_id == int(q)).limit(limit)
    rows = db.scalars(stmt).all()
    return [{"user_id":u.user_id,"username":u.username,"display_name":u.display_name,"gender":u.gender,"age":u.age,"city":u.city,"coins":u.coins,"is_blocked":u.is_blocked,"photo_status":u.photo_status} for u in rows]

@app.put("/admin/settings/{key}", dependencies=[Depends(require_admin)])
def set_setting(key: str, payload: SettingInput, db: Session = Depends(db_session)):
    if not key.replace("_", "").isalnum() or len(key)>100: raise HTTPException(400,"Invalid setting key")
    row = db.get(BotSetting, key)
    if row is None: row = BotSetting(key=key, value=payload.value); db.add(row)
    else: row.value = payload.value
    db.commit(); return {"key":key,"value":row.value}

@app.get("/admin/settings", dependencies=[Depends(require_admin)])
def get_settings(db: Session = Depends(db_session)):
    return {r.key:r.value for r in db.scalars(select(BotSetting)).all()}

@app.get("/admin/photos/pending", dependencies=[Depends(require_admin)])
def pending_photos(db: Session = Depends(db_session)):
    return [{"id":p.id,"user_id":p.user_id,"file_id":p.file_id,"created_at":p.created_at.isoformat()} for p in db.scalars(select(PhotoReview).where(PhotoReview.status=="pending").order_by(PhotoReview.created_at).limit(200)).all()]

@app.post("/admin/photos/{review_id}/decision", dependencies=[Depends(require_admin)])
def decide_photo(review_id: int, payload: PhotoDecision, db: Session = Depends(db_session)):
    p = db.get(PhotoReview, review_id)
    if not p or p.status != "pending": raise HTTPException(404,"Pending review not found")
    p.status=payload.decision; admin_id=settings.admin_actor_id
    p.reviewer_id=admin_id; p.review_note=payload.note; p.reviewed_at=datetime.now(timezone.utc)
    if payload.decision == "approved":
        u=db.get(User,p.user_id)
        if u: u.photo_file_id=p.file_id; u.photo_status="approved"
    else:
        u=db.get(User,p.user_id)
        if u: u.photo_status="rejected"
    db.add(AdminAudit(admin_id=admin_id,action=f"photo_{payload.decision}",target=str(p.user_id),detail=payload.note))
    db.commit(); return {"status":p.status,"user_id":p.user_id}

@app.post("/internal/payments/event", dependencies=[Depends(require_payment_secret)])
def payment_event(payload: PaymentEvent, db: Session = Depends(db_session)):
    existing=db.scalar(select(Payment).where(Payment.provider_txn_id==payload.provider_txn_id))
    if existing:
        if existing.status == "confirmed": return {"status":"already_processed"}
        existing.status=payload.status; existing.confirmed_at=datetime.now(timezone.utc) if payload.status=="confirmed" else None
        db.commit(); return {"status":existing.status}
    p=Payment(provider=payload.provider,provider_txn_id=payload.provider_txn_id,user_id=payload.user_id,amount=payload.amount,currency=payload.currency,product_code=payload.product_code,status=payload.status,confirmed_at=datetime.now(timezone.utc) if payload.status=="confirmed" else None)
    db.add(p)
    try: db.commit()
    except IntegrityError: db.rollback(); return {"status":"already_processed"}
    return {"status":p.status,"payment_id":p.id}

@app.get("/admin/payments", dependencies=[Depends(require_admin)])
def payments(limit: int=100, db: Session=Depends(db_session)):
    limit=max(1,min(limit,500)); rows=db.scalars(select(Payment).order_by(Payment.created_at.desc()).limit(limit)).all()
    return [{"id":p.id,"user_id":p.user_id,"provider":p.provider,"transaction":p.provider_txn_id,"amount":p.amount,"currency":p.currency,"status":p.status,"product":p.product_code} for p in rows]

@app.post("/admin/broadcasts", dependencies=[Depends(require_admin)])
async def create_broadcast(payload: BroadcastInput, db: Session=Depends(db_session)):
    admin_id=settings.admin_actor_id
    job=BroadcastJob(admin_id=admin_id,source_chat_id=payload.source_chat_id,source_message_id=payload.source_message_id,mode=payload.mode)
    db.add(job); db.commit(); db.refresh(job)
    if store: await store.enqueue_broadcast(job.id)
    db.add(AdminAudit(admin_id=admin_id,action="broadcast_queued",target=str(job.id),detail=payload.mode)); db.commit()
    return {"job_id":job.id,"status":"queued"}

@app.post("/admin/chats/access", dependencies=[Depends(require_admin)])
def grant_chat_access(payload: ChatAccessInput, db: Session=Depends(db_session)):
    admin_id=settings.admin_actor_id
    if payload.access_mode=="mutual_consent" and not payload.granted_by: raise HTTPException(400,"Mutual consent evidence is required")
    row=ChatAudit(chat_id=payload.chat_id,requester_id=admin_id,reason=payload.reason,access_mode=payload.access_mode,granted_by=payload.granted_by)
    db.add(row); db.add(AdminAudit(admin_id=admin_id,action="chat_access_recorded",target=payload.chat_id,detail=payload.access_mode)); db.commit()
    return {"id":row.id,"access_mode":row.access_mode}

@app.get("/admin/chats/access", dependencies=[Depends(require_admin)])
def chat_access(db: Session=Depends(db_session)):
    rows=db.scalars(select(ChatAudit).order_by(ChatAudit.created_at.desc()).limit(200)).all()
    return [{"id":r.id,"chat_id":r.chat_id,"requester_id":r.requester_id,"reason":r.reason,"access_mode":r.access_mode,"granted_by":r.granted_by} for r in rows]
