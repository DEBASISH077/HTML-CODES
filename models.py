from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core import Base, utcnow


class Customer(Base):
    __tablename__ = "customers"
    __table_args__ = (
        # Unique email ONLY for active rows (soft-deleted emails can be reused)
        Index(
            "uq_customers_active_email",
            "email",
            unique=True,
            sqlite_where=text("deleted_at IS NULL"),
        ),
        # Partial indexes keep 100k-row list queries well under 300 ms
        Index("ix_customers_active_status_id", "status", "id", sqlite_where=text("deleted_at IS NULL")),
        Index("ix_customers_active_country_id", "country", "id", sqlite_where=text("deleted_at IS NULL")),
        Index("ix_customers_active_created_id", "created_at", "id", sqlite_where=text("deleted_at IS NULL")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    first_name: Mapped[str] = mapped_column(String(100), nullable=False)
    last_name: Mapped[str] = mapped_column(String(100), nullable=False)
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    country: Mapped[str | None] = mapped_column(String(64), nullable=True)
    custom_attributes: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)

    tags: Mapped[list["CustomerTag"]] = relationship(cascade="all, delete-orphan", lazy="selectin")
    consents: Mapped[list["CustomerConsent"]] = relationship(cascade="all, delete-orphan", lazy="selectin")


class CustomerTag(Base):
    __tablename__ = "customer_tags"
    __table_args__ = (Index("ix_customer_tags_tag_customer", "tag", "customer_id"),)

    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), primary_key=True)
    tag: Mapped[str] = mapped_column(String(64), primary_key=True)


class CustomerConsent(Base):
    __tablename__ = "customer_consents"
    __table_args__ = (
        UniqueConstraint("customer_id", "channel", name="uq_customer_channel"),
        Index("ix_consents_channel_status_customer", "channel", "status", "customer_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), nullable=False)
    channel: Mapped[str] = mapped_column(String(16), nullable=False)  # email, sms, push
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # opted_in, opted_out, pending
    source: Mapped[str] = mapped_column(String(64), nullable=False, default="api")
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)