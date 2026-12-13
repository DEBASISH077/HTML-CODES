import logging
import time
import uuid
from collections.abc import Awaitable, Callable

from fastapi import Depends, FastAPI, Query, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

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


def create_app() -> FastAPI:
    setup_logging()
    app = FastAPI(title=settings.app_name, version="0.1.0")

    # Consistent JSON error responses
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
            content={
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": "Request validation failed",
                    "details": exc.errors(),
                    "request_id": request_id_var.get(),
                }
            },
        )

    # Request ID & structured access log middleware
    @app.middleware("http")
    async def request_id_middleware(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        req_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        token = request_id_var.set(req_id)
        start = time.perf_counter()
        try:
            response = await call_next(request)
            elapsed_ms = (time.perf_counter() - start) * 1000
            response.headers["X-Request-ID"] = req_id
            logger.info("%s %s -> %s (%.1f ms)", request.method, request.url.path, response.status_code, elapsed_ms)
            return response
        finally:
            request_id_var.reset(token)

    @app.get("/api/v1/health")
    def health(db: Session = Depends(get_db)) -> dict[str, str]:
        db.execute(text("SELECT 1"))
        return {"status": "ok", "database": "connected"}

    @app.post("/api/v1/customers", response_model=CustomerOut, status_code=status.HTTP_201_CREATED)
    def create_customer(body: CustomerCreate, svc: CustomerService = Depends(get_service)) -> CustomerOut:
        return svc.create(body)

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
        svc: CustomerService = Depends(get_service),
    ) -> CustomerPage:
        return svc.list_customers(
            limit=limit,
            cursor=cursor,
            sort_by=sort_by,
            sort_dir=sort_dir,
            search=search,
            status=status_filter,
            country=country,
            tag=tag,
            consent_channel=consent_channel,
            consent_status=consent_status,
        )

    @app.get("/api/v1/customers/{customer_id}", response_model=CustomerOut)
    def get_customer(customer_id: int, svc: CustomerService = Depends(get_service)) -> CustomerOut:
        return svc.get(customer_id)

    @app.patch("/api/v1/customers/{customer_id}", response_model=CustomerOut)
    def update_customer(
        customer_id: int, body: CustomerUpdate, svc: CustomerService = Depends(get_service)
    ) -> CustomerOut:
        return svc.update(customer_id, body)

    @app.delete("/api/v1/customers/{customer_id}", status_code=status.HTTP_204_NO_CONTENT)
    def delete_customer(customer_id: int, svc: CustomerService = Depends(get_service)) -> Response:
        svc.delete(customer_id)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.get("/api/v1/customers/{customer_id}/consents", response_model=list[ConsentOut])
    def list_consents(customer_id: int, svc: CustomerService = Depends(get_service)) -> list[ConsentOut]:
        return svc.list_consents(customer_id)

    @app.put("/api/v1/customers/{customer_id}/consents", response_model=ConsentOut)
    def upsert_consent(
        customer_id: int, body: ConsentIn, svc: CustomerService = Depends(get_service)
    ) -> ConsentOut:
        return svc.upsert_consent(customer_id, body)

    return app


app = create_app()