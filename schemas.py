from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

StatusType = Literal["active", "inactive", "bounced"]
ChannelType = Literal["email", "sms", "push"]
ConsentType = Literal["opted_in", "opted_out", "pending"]
SortField = Literal["id", "created_at", "email", "first_name"]
SortDir = Literal["asc", "desc"]


class ConsentIn(BaseModel):
    channel: ChannelType
    status: ConsentType
    source: str = Field(default="api", min_length=1, max_length=64)


class ConsentOut(ConsentIn):
    updated_at: datetime
    model_config = ConfigDict(from_attributes=True)


class CustomerCreate(BaseModel):
    email: EmailStr
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    phone: str | None = None
    status: StatusType = "active"
    country: str | None = None
    tags: list[str] = Field(default_factory=list)
    custom_attributes: dict[str, Any] = Field(default_factory=dict)
    consents: list[ConsentIn] = Field(default_factory=list)

    @field_validator("email")
    @classmethod
    def clean_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()

    @field_validator("tags")
    @classmethod
    def clean_tags(cls, value: list[str]) -> list[str]:
        return sorted({tag.strip().lower() for tag in value if tag.strip()})

    @field_validator("consents")
    @classmethod
    def unique_channels(cls, value: list[ConsentIn]) -> list[ConsentIn]:
        channels = [c.channel for c in value]
        if len(channels) != len(set(channels)):
            raise ValueError("Duplicate consent channels are not allowed")
        return value


class CustomerUpdate(BaseModel):
    email: EmailStr | None = None
    first_name: str | None = Field(default=None, min_length=1, max_length=100)
    last_name: str | None = Field(default=None, min_length=1, max_length=100)
    phone: str | None = None
    status: StatusType | None = None
    country: str | None = None
    tags: list[str] | None = None
    custom_attributes: dict[str, Any] | None = None

    @field_validator("email")
    @classmethod
    def clean_email(cls, value: EmailStr | None) -> str | None:
        return str(value).strip().lower() if value else None

    @field_validator("tags")
    @classmethod
    def clean_tags(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return sorted({tag.strip().lower() for tag in value if tag.strip()})


class CustomerOut(BaseModel):
    id: int
    email: EmailStr
    first_name: str
    last_name: str
    phone: str | None
    status: StatusType
    country: str | None
    tags: list[str]
    custom_attributes: dict[str, Any]
    consents: list[ConsentOut]
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)

    @field_validator("tags", mode="before")
    @classmethod
    def tags_to_strings(cls, value: Any) -> list[str]:
        # Converts CustomerTag database rows into plain strings
        return sorted(item.tag if hasattr(item, "tag") else str(item) for item in (value or []))


class CustomerPage(BaseModel):
    items: list[CustomerOut]
    next_cursor: str | None
    has_more: bool
    limit: int