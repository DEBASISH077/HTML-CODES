import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import Depends, FastAPI, Query, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.auth import RateLimiter, add_audit, require_access
from app.auth import router as auth_router
from app.core import AppError, get_db, request_id_var, settings, setup_logging
from app.schemas import (
    ChannelType,
    ConsentIn,
    ConsentOut,
    ConsentType,
    CustomerCreate,
    CustomerOut,
    CustomerPage,
    CustomerUpdate,
    SortDir,
    SortField,
    StatusType,
)
from app.service import CustomerService

logger = logging.getLogger("app.http")


def get_service(db: Session = Depends(get_db)) -> CustomerService:
    return CustomerService(db)


def create_app(rate_limit: int | None = None) -> FastAPI:
    setup_logging()
    app = FastAPI(title=settings.app_name, version="0.2.0")
    limiter = RateLimiter()
    limit_per_min = rate_limit if rate_limit is not None else settings.rate_limit_per_minute

    @app.exception_handler(AppError)
    def handle_app_error(_: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message, "request_id": request_id_var.get()}},
        )

    @app.exception_handler(RequestValidationError)
    def handle_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={"error": {"code": "VALIDATION_ERROR", "message": "Validation failed", "details": exc.errors(), "request_id": request_id_var.get()}},
        )

    @app.middleware("http")
    async def request_middleware(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        req_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        token = request_id_var.set(req_id)
        start = time.perf_counter()
        try:
            # D4: Rate limit (skip /health)
            remaining = None
            if request.url.path != "/api/v1/health":
                caller = request.headers.get("Authorization") or request.headers.get("X-API-Key") or (request.client.host if request.client else "local")
                ok, remaining = limiter.allow(caller, limit_per_min)
                if not ok:
                    return JSONResponse(
                        status_code=429,
                        headers={"X-Request-ID": req_id, "X-RateLimit-Limit": str(limit_per_min), "X-RateLimit-Remaining": "0", "Retry-After": "60"},
                        content={"error": {"code": "RATE_LIMITED", "message": "Too many requests", "request_id": req_id}},
                    )

            response = await call_next(request)
            response.headers["X-Request-ID"] = req_id
            if remaining is not None:
                response.headers["X-RateLimit-Limit"] = str(limit_per_min)
                response.headers["X-RateLimit-Remaining"] = str(remaining)
            logger.info("%s %s -> %s (%.1f ms)", request.method, request.url.path, response.status_code, (time.perf_counter() - start) * 1000)
            return response
        finally:
            request_id_var.reset(token)

    app.include_router(auth_router)

    @app.get("/api/v1/health")
    def health(db: Session = Depends(get_db)) -> dict[str, str]:
        db.execute(text("SELECT 1"))
        return {"status": "ok", "database": "connected"}

    @app.post("/api/v1/customers", response_model=CustomerOut, status_code=status.HTTP_201_CREATED)
    def create_customer(
        body: CustomerCreate,
        actor: dict[str, Any] = Depends(require_access(("admin", "marketer"), scope="customers:write")),
        db: Session = Depends(get_db),
        svc: CustomerService = Depends(get_service),
    ) -> CustomerOut:
        created = svc.create(body)
        add_audit(db, actor["actor"], "customer.create", "customer", str(created.id))
        return created

    @app.get("/api/v1/customers", response_model=CustomerPage)
    def list_customers(
        limit: int = Query(default=25, ge=1, le=100),
        cursor: str | None = None,
        sort_by: SortField = "id",
        sort_dir: SortDir = "desc",
        search: str | None = None,
        status_filter: StatusType | None = Query(default=None, alias="status"),
        country: str | None = None,
        tag: str | None = None,
        consent_channel: ChannelType | None = None,
        consent_status: ConsentType | None = None,
        _: dict[str, Any] = Depends(require_access(("admin", "marketer", "analyst", "viewer"), scope="customers:read")),
        svc: CustomerService = Depends(get_service),
    ) -> CustomerPage:
        return svc.list_customers(
            limit=limit, cursor=cursor, sort_by=sort_by, sort_dir=sort_dir,
            search=search, status=status_filter, country=country, tag=tag,
            consent_channel=consent_channel, consent_status=consent_status,
        )

    @app.get("/api/v1/customers/{customer_id}", response_model=CustomerOut)
    def get_customer(
        customer_id: int,
        _: dict[str, Any] = Depends(require_access(("admin", "marketer", "analyst", "viewer"), scope="customers:read")),
        svc: CustomerService = Depends(get_service),
    ) -> CustomerOut:
        return svc.get(customer_id)

    @app.patch("/api/v1/customers/{customer_id}", response_model=CustomerOut)
    def update_customer(
        customer_id: int,
        body: CustomerUpdate,
        actor: dict[str, Any] = Depends(require_access(("admin", "marketer"), scope="customers:write")),
        db: Session = Depends(get_db),
        svc: CustomerService = Depends(get_service),
    ) -> CustomerOut:
        updated = svc.update(customer_id, body)
        add_audit(db, actor["actor"], "customer.update", "customer", str(customer_id))
        return updated

    @app.delete("/api/v1/customers/{customer_id}", status_code=status.HTTP_204_NO_CONTENT)
    def delete_customer(
        customer_id: int,
        actor: dict[str, Any] = Depends(require_access(("admin",), scope="customers:delete")),
        db: Session = Depends(get_db),
        svc: CustomerService = Depends(get_service),
    ) -> Response:
        svc.delete(customer_id)
        add_audit(db, actor["actor"], "customer.delete", "customer", str(customer_id))
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.get("/api/v1/customers/{customer_id}/consents", response_model=list[ConsentOut])
    def list_consents(
        customer_id: int,
        _: dict[str, Any] = Depends(require_access(("admin", "marketer", "analyst", "viewer"), scope="customers:read")),
        svc: CustomerService = Depends(get_service),
    ) -> list[ConsentOut]:
        return svc.list_consents(customer_id)

    @app.put("/api/v1/customers/{customer_id}/consents", response_model=ConsentOut)
    def upsert_consent(
        customer_id: int,
        body: ConsentIn,
        actor: dict[str, Any] = Depends(require_access(("admin", "marketer"), scope="customers:write")),
        db: Session = Depends(get_db),
        svc: CustomerService = Depends(get_service),
    ) -> ConsentOut:
        res = svc.upsert_consent(customer_id, body)
        add_audit(db, actor["actor"], "consent.upsert", "customer", str(customer_id))
        return res

    return app


app = create_app()