from collections.abc import Generator
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

import app.models  # noqa: F401
from app.core import Base, get_db, make_engine
from app.main import create_app


def make_client(tmp_path: Path, rate_limit: int = 100) -> TestClient:
    eng = make_engine(f"sqlite:///{tmp_path / 'm2.db'}")
    Base.metadata.create_all(bind=eng)
    SessionCls = sessionmaker(bind=eng, autoflush=False, autocommit=False)
    app = create_app(rate_limit=rate_limit)

    def override_db() -> Generator[Session, None, None]:
        db = SessionCls()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_db
    return TestClient(app)


def signup(c: TestClient, email: str) -> tuple[int, dict[str, str], str]:
    u = c.post("/api/v1/auth/register", json={"email": email, "password": "password123"}).json()
    tok = c.post("/api/v1/auth/login", json={"email": email, "password": "password123"}).json()
    return u["id"], {"Authorization": f"Bearer {tok['access_token']}"}, tok["refresh_token"]


def test_m2_auth_rbac_keys_and_audit(tmp_path: Path) -> None:
    c = make_client(tmp_path)

    # D1: Unauthenticated -> 401; login, refresh, logout work
    assert c.get("/api/v1/customers").status_code == 401
    _, admin_h, ref = signup(c, "admin@example.com")
    assert c.get("/api/v1/auth/me", headers=admin_h).json()["role"] == "admin"
    new_ref = c.post("/api/v1/auth/refresh", json={"refresh_token": ref}).json()["refresh_token"]
    assert c.post("/api/v1/auth/logout", json={"refresh_token": new_ref}).status_code == 204
    assert c.post("/api/v1/auth/refresh", json={"refresh_token": new_ref}).status_code == 401

    # D2: 4 roles (admin, marketer, analyst, viewer)
    m_id, mark_h, _ = signup(c, "m@example.com")
    a_id, ana_h, _ = signup(c, "a@example.com")
    _, view_h, _ = signup(c, "v@example.com")
    assert c.patch(f"/api/v1/users/{m_id}/role", json={"role": "marketer"}, headers=admin_h).status_code == 200
    assert c.patch(f"/api/v1/users/{a_id}/role", json={"role": "analyst"}, headers=admin_h).status_code == 200

    cust = {"email": "c1@example.com", "first_name": "A", "last_name": "B"}
    assert c.post("/api/v1/customers", json=cust, headers=view_h).status_code == 403
    cid = c.post("/api/v1/customers", json=cust, headers=mark_h).json()["id"]
    assert c.delete(f"/api/v1/customers/{cid}", headers=mark_h).status_code == 403
    assert c.delete(f"/api/v1/customers/{cid}", headers=admin_h).status_code == 204

    # D3: Scoped API key (read allowed, write forbidden, revoke -> 401)
    key = c.post("/api/v1/api-keys", json={"name": "sync", "scopes": ["customers:read"]}, headers=admin_h).json()
    key_h = {"X-API-Key": key["raw_key"]}
    assert c.get("/api/v1/customers", headers=key_h).status_code == 200
    assert c.post("/api/v1/customers", json=cust, headers=key_h).status_code == 403
    assert c.delete(f"/api/v1/api-keys/{key['id']}", headers=admin_h).status_code == 204
    assert c.get("/api/v1/customers", headers=key_h).status_code == 401

    # D5: Audit logs (viewer -> 403, analyst -> 200 with customer.create recorded)
    assert c.get("/api/v1/audit-logs", headers=view_h).status_code == 403
    logs = c.get("/api/v1/audit-logs?action=customer.create", headers=ana_h)
    assert logs.status_code == 200 and len(logs.json()) == 1


def test_m2_rate_limit(tmp_path: Path) -> None:
    c = make_client(tmp_path, rate_limit=3)
    for _ in range(3):
        assert c.get("/api/v1/customers").status_code == 401
    blocked = c.get("/api/v1/customers")
    assert blocked.status_code == 429 and "Retry-After" in blocked.headers