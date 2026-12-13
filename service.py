from datetime import datetime

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import AppError, utcnow
from app.models import Customer, CustomerConsent, CustomerTag
from app.schemas import (
    ConsentIn,
    ConsentOut,
    CustomerCreate,
    CustomerOut,
    CustomerPage,
    CustomerUpdate,
    SortDir,
    SortField,
)

SORT_COLUMNS = {
    "id": Customer.id,
    "created_at": Customer.created_at,
    "email": Customer.email,
    "first_name": Customer.first_name,
}


def make_cursor(customer: Customer, sort_by: SortField) -> str:
    """Turn the last customer on a page into a simple cursor token."""
    if sort_by == "id":
        return str(customer.id)
    val = getattr(customer, sort_by)
    text_val = val.isoformat() if isinstance(val, datetime) else str(val)
    return f"{text_val}|{customer.id}"


def read_cursor(cursor: str, sort_by: SortField) -> tuple[str | None, int]:
    """Read (sort_value, customer_id) back out of a cursor token."""
    try:
        if sort_by == "id":
            return None, int(cursor)
        text_val, id_str = cursor.rsplit("|", 1)
        if sort_by == "created_at":
            datetime.fromisoformat(text_val)
        return text_val, int(id_str)
    except Exception as exc:
        raise AppError("BAD_REQUEST", "Invalid pagination cursor", 400) from exc


class CustomerService:
    def __init__(self, db: Session) -> None:
        self.db = db

    def _get_active(self, customer_id: int) -> Customer:
        stmt = select(Customer).where(Customer.id == customer_id, Customer.deleted_at.is_(None))
        customer = self.db.scalar(stmt)
        if customer is None:
            raise AppError("NOT_FOUND", f"Customer {customer_id} not found", 404)
        return customer

    def _email_exists(self, email: str) -> bool:
        stmt = select(Customer.id).where(Customer.email == email, Customer.deleted_at.is_(None))
        return self.db.scalar(stmt) is not None

    def create(self, data: CustomerCreate) -> CustomerOut:
        if self._email_exists(data.email):
            raise AppError("CONFLICT", f"Email '{data.email}' already exists", 409)

        customer = Customer(
            email=data.email,
            first_name=data.first_name,
            last_name=data.last_name,
            phone=data.phone,
            status=data.status,
            country=data.country.strip().upper() if data.country else None,
            custom_attributes=data.custom_attributes,
            tags=[CustomerTag(tag=t) for t in data.tags],
            consents=[
                CustomerConsent(channel=c.channel, status=c.status, source=c.source)
                for c in data.consents
            ],
        )
        try:
            self.db.add(customer)
            self.db.flush()
            self.db.refresh(customer)
        except IntegrityError as exc:
            raise AppError("CONFLICT", f"Email '{data.email}' already exists", 409) from exc

        return CustomerOut.model_validate(customer)

    def get(self, customer_id: int) -> CustomerOut:
        return CustomerOut.model_validate(self._get_active(customer_id))

    def update(self, customer_id: int, data: CustomerUpdate) -> CustomerOut:
        customer = self._get_active(customer_id)
        updates = data.model_dump(exclude_unset=True)

        # Check email uniqueness if email is changing
        new_email = updates.get("email")
        if new_email and new_email != customer.email:
            if self._email_exists(new_email):
                raise AppError("CONFLICT", f"Email '{new_email}' already exists", 409)
            customer.email = new_email

        for field in ("first_name", "last_name", "status"):
            if updates.get(field) is not None:
                setattr(customer, field, updates[field])

        for field in ("phone", "custom_attributes"):
            if field in updates:
                setattr(customer, field, updates[field])

        if "country" in updates:
            customer.country = updates["country"].strip().upper() if updates["country"] else None

        if "tags" in updates and updates["tags"] is not None:
            desired = set(updates["tags"])
            existing = {t.tag for t in customer.tags}
            customer.tags = [t for t in customer.tags if t.tag in desired]
            for tag_name in sorted(desired - existing):
                customer.tags.append(CustomerTag(tag=tag_name))

        self.db.flush()
        self.db.refresh(customer)
        return CustomerOut.model_validate(customer)

    def delete(self, customer_id: int) -> None:
        customer = self._get_active(customer_id)
        customer.deleted_at = utcnow()
        self.db.flush()

    def list_consents(self, customer_id: int) -> list[ConsentOut]:
        customer = self._get_active(customer_id)
        return [ConsentOut.model_validate(c) for c in customer.consents]

    def upsert_consent(self, customer_id: int, data: ConsentIn) -> ConsentOut:
        self._get_active(customer_id)
        stmt = select(CustomerConsent).where(
            CustomerConsent.customer_id == customer_id,
            CustomerConsent.channel == data.channel,
        )
        record = self.db.scalar(stmt)

        if record is None:
            record = CustomerConsent(
                customer_id=customer_id,
                channel=data.channel,
                status=data.status,
                source=data.source,
            )
            self.db.add(record)
        else:
            record.status = data.status
            record.source = data.source
            record.updated_at = utcnow()

        self.db.flush()
        return ConsentOut.model_validate(record)

    def list_customers(
        self,
        *,
        limit: int = 25,
        cursor: str | None = None,
        sort_by: SortField = "id",
        sort_dir: SortDir = "desc",
        search: str | None = None,
        status: str | None = None,
        country: str | None = None,
        tag: str | None = None,
        consent_channel: str | None = None,
        consent_status: str | None = None,
    ) -> CustomerPage:
        if (consent_channel is None) != (consent_status is None):
            raise AppError("BAD_REQUEST", "Provide both consent_channel and consent_status", 400)

        col = SORT_COLUMNS[sort_by]
        stmt = select(Customer).where(Customer.deleted_at.is_(None))

        # 1. Filters
        if status:
            stmt = stmt.where(Customer.status == status)
        if country:
            stmt = stmt.where(Customer.country == country.strip().upper())
        if search:
            pattern = f"%{search.strip().lower()}%"
            stmt = stmt.where(
                or_(
                    Customer.email.ilike(pattern),
                    Customer.first_name.ilike(pattern),
                    Customer.last_name.ilike(pattern),
                )
            )
        if tag:
            stmt = stmt.where(
                exists(
                    select(1).where(
                        CustomerTag.customer_id == Customer.id,
                        CustomerTag.tag == tag.strip().lower(),
                    )
                )
            )
        if consent_channel and consent_status:
            stmt = stmt.where(
                exists(
                    select(1).where(
                        CustomerConsent.customer_id == Customer.id,
                        CustomerConsent.channel == consent_channel,
                        CustomerConsent.status == consent_status,
                    )
                )
            )

        # 2. Cursor pagination (fast keyset lookup instead of slow OFFSET)
        if cursor:
            cursor_val, cursor_id = read_cursor(cursor, sort_by)
            if sort_by == "id":
                stmt = stmt.where(Customer.id < cursor_id if sort_dir == "desc" else Customer.id > cursor_id)
            elif cursor_val is not None:
                val: object = datetime.fromisoformat(cursor_val) if sort_by == "created_at" else cursor_val
                if sort_dir == "desc":
                    stmt = stmt.where(or_(col < val, and_(col == val, Customer.id < cursor_id)))
                else:
                    stmt = stmt.where(or_(col > val, and_(col == val, Customer.id > cursor_id)))

        # 3. Sorting (always tie-break by id so pages never skip or repeat rows)
        if sort_by == "id":
            stmt = stmt.order_by(Customer.id.desc() if sort_dir == "desc" else Customer.id.asc())
        elif sort_dir == "desc":
            stmt = stmt.order_by(col.desc(), Customer.id.desc())
        else:
            stmt = stmt.order_by(col.asc(), Customer.id.asc())

        # Fetch 1 extra row to check if another page exists
        rows = list(self.db.scalars(stmt.limit(limit + 1)))
        has_more = len(rows) > limit
        page_items = rows[:limit]
        next_cursor = make_cursor(page_items[-1], sort_by) if has_more and page_items else None

        return CustomerPage(
            items=[CustomerOut.model_validate(r) for r in page_items],
            next_cursor=next_cursor,
            has_more=has_more,
            limit=limit,
        )