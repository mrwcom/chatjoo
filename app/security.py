import hmac
from fastapi import Header, HTTPException
from .config import settings

def require_admin(authorization: str | None = Header(default=None)) -> str:
    expected = settings.admin_api_token
    supplied = authorization.removeprefix("Bearer ") if authorization else ""
    if len(expected) < 32 or not hmac.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="Unauthorized")
    return supplied

def require_payment_secret(x_payment_secret: str | None = Header(default=None)):
    expected = settings.payment_webhook_secret
    if len(expected) < 32 or not hmac.compare_digest(x_payment_secret or "", expected):
        raise HTTPException(status_code=401, detail="Unauthorized")
