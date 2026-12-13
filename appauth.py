import hashlib
import hmac
import secrets
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

import jwt
from fastapi import APIRouter, Depends, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import AppError, get_db, request_id_var, settings
from app.models import ApiKey, AuditLog, RefreshToken, User

router = APIRouter(prefix="/api/v1", tags=["Auth & Security"])
bearer = HTTPBearer(auto_error=False)
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


# --- Small Request Models ---
class AuthBody(BaseModel):
    email: EmailStr
    password: str = Field(min_length=6)


class RefreshBody(BaseModel):
    refresh_token: str


class RoleBody(BaseModel):
    role: Literal["admin", "marketer", "analyst", "viewer"]


class KeyBody(BaseModel):
    name: str = Field(min_length=1)
    scopes: list[Literal["customers:read", "customers:write", "customers:delete", "audit:read"]]


# --- Password, Token & Audit Helpers ---
def hash_pw(pw: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.scrypt(pw.encode(), salt=salt.encode(), n=16384, r=8, p=1).hex()
    return f"{salt}${digest}"


def check_pw(pw: str, stored: str) -> bool:
    salt, expected = stored.split("$", 1)
    digest = hashlib.scrypt(pw.encode(), salt=salt.encode(), n=16384, r=8, p=1).hex()
    return hmac.compare_digest(digest, expected)


def sha256(val: str) -> str:
    return hashlib.sha256(val.encode()).hexdigest()


def make_jwt(user_id: int, role: str, kind: str, minutes: int) -> str:
    now = datetime.now(timezone.utc)
    payload = {"sub": str(user_id), "role": role, "kind": kind, "jti": str(uuid.uuid4()), "exp": now + timedelta(minutes=minutes)}
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def read_jwt(token: str, kind: str) -> dict[str, Any]:
    try:
        data = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError as exc:
        raise AppError("UNAUTHORIZED", "Invalid or expired token", 401) from exc
    if data.get("kind") != kind:
        raise AppError("UNAUTHORIZED", "Wrong token type", 401)
    return data


def add_audit(db: Session, actor: str, action: str, resource: str, resource_id: str | None = None) -> None:
    db.add(AuditLog(actor=actor, action=action, resource=resource, resource_id=resource_id, request_id=request_id_var.get()))
    db.flush()


# --- Simple Sliding-Window Rate Limiter ---
class RateLimiter:
    def __init__(self) -> None:
        self.hits: dict[str, list[float]] = {}

    def allow(self, key: str, limit: int) -> tuple[bool, int]:
        now = time.monotonic()
        recent = [t for t in self.hits.get(key, []) if now - t < 60]
        if len(recent) >= limit:
            self.hits[key] = recent
            return False, 0
        recent.append(now)
        self.hits[key] = recent
        return True, limit - len(recent)


# --- Who Is Calling? (JWT or API Key) ---
def current_actor(
    creds: HTTPAuthorizationCredentials | None = Depends(bearer),
    raw_key: str | None = Depends(api_key_header),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if creds:
        data = read_jwt(creds.credentials, "access")
        user = db.get(User, int(data["sub"]))
        if not user:
            raise AppError("UNAUTHORIZED", "User not found", 401)
        return {"actor": f"user:{user.id}", "id": user.id, "role": user.role, "email": user.email, "scopes": []}

    if raw_key:
        key = db.scalar(select(ApiKey).where(ApiKey.key_hash == sha256(raw_key), ApiKey.is_active.is_(True)))
        if not key:
            raise AppError("UNAUTHORIZED", "Invalid API key", 401)
        return {"actor": f"key:{key.id}", "id": key.id, "role": None, "email": None, "scopes": list(key.scopes)}

    raise AppError("UNAUTHORIZED", "Login or API key required", 401)


def require_access(roles: tuple[str, ...], scope: str | None = None) -> Callable[..., dict[str, Any]]:
    def check(actor: dict[str, Any] = Depends(current_actor)) -> dict[str, Any]:
        if actor["role"]:
            if actor["role"] not in roles:
                raise AppError("FORBIDDEN", "Permission denied", 403)
            return actor
        if not scope or scope not in actor["scopes"]:
            raise AppError("FORBIDDEN", "API key missing scope", 403)
        return actor

    return check


# --- D1: Auth Routes ---
@router.post("/auth/register", status_code=status.HTTP_201_CREATED)
def register(body: AuthBody, db: Session = Depends(get_db)) -> dict[str, Any]:
    email = str(body.email).strip().lower()
    if db.scalar(select(User.id).where(User.email == email)):
        raise AppError("CONFLICT", "Email already registered", 409)
    role = "admin" if (db.scalar(select(func.count(User.id))) or 0) == 0 else "viewer"
    user = User(email=email, password_hash=hash_pw(body.password), role=role)
    db.add(user)
    db.flush()
    add_audit(db, f"user:{user.id}", "user.register", "user", str(user.id))
    return {"id": user.id, "email": user.email, "role": user.role}


@router.post("/auth/login")
def login(body: AuthBody, db: Session = Depends(get_db)) -> dict[str, str]:
    user = db.scalar(select(User).where(User.email == str(body.email).strip().lower()))
    if not user or not check_pw(body.password, user.password_hash):
        raise AppError("UNAUTHORIZED", "Wrong email or password", 401)
    access = make_jwt(user.id, user.role, "access", 30)
    refresh = make_jwt(user.id, user.role, "refresh", 60 * 24 * 7)
    db.add(RefreshToken(user_id=user.id, token_hash=sha256(refresh)))
    add_audit(db, f"user:{user.id}", "auth.login", "user", str(user.id))
    return {"access_token": access, "refresh_token": refresh, "token_type": "bearer"}


@router.post("/auth/refresh")
def refresh(body: RefreshBody, db: Session = Depends(get_db)) -> dict[str, str]:
    data = read_jwt(body.refresh_token, "refresh")
    row = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == sha256(body.refresh_token)))
    user = db.get(User, int(data["sub"]))
    if not row or row.revoked or not user:
        raise AppError("UNAUTHORIZED", "Refresh token revoked or invalid", 401)
    row.revoked = True
    new_access = make_jwt(user.id, user.role, "access", 30)
    new_refresh = make_jwt(user.id, user.role, "refresh", 60 * 24 * 7)
    db.add(RefreshToken(user_id=user.id, token_hash=sha256(new_refresh)))
    return {"access_token": new_access, "refresh_token": new_refresh, "token_type": "bearer"}


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(body: RefreshBody, db: Session = Depends(get_db)) -> None:
    row = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == sha256(body.refresh_token)))
    if row:
        row.revoked = True
        add_audit(db, f"user:{row.user_id}", "auth.logout", "user", str(row.user_id))


@router.get("/auth/me")
def me(actor: dict[str, Any] = Depends(current_actor)) -> dict[str, Any]:
    return {"id": actor["id"], "email": actor["email"], "role": actor["role"]}


# --- D2: Role Update (Admin only) ---
@router.patch("/users/{user_id}/role")
def set_role(
    user_id: int,
    body: RoleBody,
    actor: dict[str, Any] = Depends(require_access(("admin",))),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    user = db.get(User, user_id)
    if not user:
        raise AppError("NOT_FOUND", "User not found", 404)
    user.role = body.role
    add_audit(db, actor["actor"], "user.role_update", "user", str(user.id))
    return {"id": user.id, "email": user.email, "role": user.role}


# --- D3: Scoped API Keys ---
@router.post("/api-keys", status_code=status.HTTP_201_CREATED)
def create_key(
    body: KeyBody,
    actor: dict[str, Any] = Depends(require_access(("admin", "marketer"))),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    raw_key = f"mk_live_{secrets.token_urlsafe(24)}"
    key = ApiKey(name=body.name, key_hash=sha256(raw_key), scopes=list(body.scopes), owner_id=actor["id"])
    db.add(key)
    db.flush()
    add_audit(db, actor["actor"], "api_key.create", "api_key", str(key.id))
    return {"id": key.id, "name": key.name, "scopes": key.scopes, "raw_key": raw_key}


@router.get("/api-keys")
def list_keys(
    actor: dict[str, Any] = Depends(require_access(("admin", "marketer"))),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    stmt = select(ApiKey).order_by(ApiKey.id.desc())
    if actor["role"] != "admin":
        stmt = stmt.where(ApiKey.owner_id == actor["id"])
    return [{"id": k.id, "name": k.name, "scopes": k.scopes, "is_active": k.is_active} for k in db.scalars(stmt)]


@router.delete("/api-keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_key(
    key_id: int,
    actor: dict[str, Any] = Depends(require_access(("admin", "marketer"))),
    db: Session = Depends(get_db),
) -> None:
    key = db.get(ApiKey, key_id)
    if not key:
        raise AppError("NOT_FOUND", "API key not found", 404)
    if actor["role"] != "admin" and key.owner_id != actor["id"]:
        raise AppError("FORBIDDEN", "Not your API key", 403)
    key.is_active = False
    add_audit(db, actor["actor"], "api_key.revoke", "api_key", str(key.id))


# --- D5: Audit Logs (Admin & Analyst only) ---
@router.get("/audit-logs")
def list_audit_logs(
    action: str | None = None,
    limit: int = 25,
    _: dict[str, Any] = Depends(require_access(("admin", "analyst"), scope="audit:read")),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    stmt = select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    return [
        {"id": r.id, "actor": r.actor, "action": r.action, "resource": r.resource, "resource_id": r.resource_id, "request_id": r.request_id}
        for r in db.scalars(stmt)
    ]