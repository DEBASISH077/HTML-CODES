from collections.abc import Generator
from pathlib import Path

import pytest  # type: ignore[import-not-found]
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

import app.models  # noqa: F401
from app.core import AppError, Base, get_db, make_engine
from app.main import create_app
from app.schemas import CustomerCreate
from app.service import CustomerService


@pytest.fixture
def db_session(tmp_path: Path) -> Generator[Session, None, None]:
    eng = make_engine(f"sqlite:///{tmp_path / 'unit.db'}")
    Base.metadata.create_all(bind=eng)
    db = sessionmaker(bind=eng, autoflush=False, autocommit=False)()
    try:
        yield db
    finally:
        db.close()
        eng.dispose()


@pytest.fixture
def client(tmp_path: Path) -> Generator[TestClient, None, None]:
    eng = make_engine(f"sqlite:///{tmp_path / 'api.db'}")
    Base.metadata.create_all(bind=eng)
    SessionCls = sessionmaker(bind=eng, autoflush=False, autocommit=False)
    app = create_app()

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
    with TestClient(app) as c:
        yield c
    eng.dispose()


def test_service_without_http(db_session: Session) -> None:
    svc = CustomerService(db_session)
    dto = CustomerCreate(email="Bob@Example.com", first_name="Bob", last_name="Roy")

    created = svc.create(dto)
    assert created.email == "bob@example.com"

    with pytest.raises(AppError) as err:
        svc.create(dto)
    assert err.value.status_code == 409


def test_all_m1_endpoints(client: TestClient) -> None:
    # D1: Health + X-Request-ID
    health = client.get("/api/v1/health")
    assert health.status_code == 200
    assert "X-Request-ID" in health.headers

    # D2, D4, D5: Create, duplicate 409, PATCH tags/JSON, upsert consent
    payload = {
        "email": "Alice@Example.com",
        "first_name": "Alice",
        "last_name": "Smith",
        "country": "in",
        "tags": ["VIP"],
        "custom_attributes": {"tier": "gold"},
        "consents": [{"channel": "email", "status": "opted_in", "source": "signup"}],
    }
    res = client.post("/api/v1/customers", json=payload)
    assert res.status_code == 201
    cid = res.json()["id"]

    assert client.post("/api/v1/customers", json=payload).status_code == 409

    patched = client.patch(f"/api/v1/customers/{cid}", json={"tags": ["vip", "beta"]})
    assert patched.status_code == 200
    assert patched.json()["tags"] == ["beta", "vip"]

    sms = client.put(
        f"/api/v1/customers/{cid}/consents",
        json={"channel": "sms", "status": "opted_out", "source": "api"},
    )
    assert sms.status_code == 200
    assert len(client.get(f"/api/v1/customers/{cid}/consents").json()) == 2

    # D2: Soft delete -> 404, and deleted email can be reused
    assert client.delete(f"/api/v1/customers/{cid}").status_code == 204
    assert client.get(f"/api/v1/customers/{cid}").status_code == 404
    assert client.post("/api/v1/customers", json=payload).status_code == 201

    # D3: Filter + sort + cursor pagination
    for i in range(3):
        client.post(
            "/api/v1/customers",
            json={
                "email": f"u{i}@example.com",
                "first_name": f"U{i}",
                "last_name": "User",
                "country": "IN",
                "tags": ["vip"],
            },
        )
    p1 = client.get("/api/v1/customers?limit=2&tag=vip&sort_by=email&sort_dir=asc")
    assert p1.status_code == 200
    assert len(p1.json()["items"]) == 2
    assert p1.json()["has_more"] is True

    p2 = client.get(
        f"/api/v1/customers?limit=2&tag=vip&sort_by=email&sort_dir=asc&cursor={p1.json()['next_cursor']}"
    )
    assert p2.status_code == 200
    assert len(p2.json()["items"]) == 2