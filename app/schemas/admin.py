from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

USERNAME_PATTERN = r"^[a-z0-9][a-z0-9._-]{2,39}$"


class SchoolIn(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    code: str = Field(min_length=2, max_length=20, pattern=r"^[A-Za-z0-9-]+$")
    address: str = Field(default="", max_length=500)
    city: str = Field(default="", max_length=100)

    @field_validator("code")
    @classmethod
    def upper(cls, v: str) -> str:
        return v.upper()


class SchoolUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=200)
    address: str | None = Field(default=None, max_length=500)
    city: str | None = Field(default=None, max_length=100)


class SchoolOut(BaseModel):
    id: UUID
    name: str
    code: str
    address: str
    city: str
    status: str
    created_at: datetime
    admin_count: int = 0


class SchoolAdminIn(BaseModel):
    username: str = Field(pattern=USERNAME_PATTERN)
    full_name: str = Field(min_length=2, max_length=200)
    school_ids: list[UUID] = Field(min_length=1)

    @field_validator("username", mode="before")
    @classmethod
    def lower(cls, v: str) -> str:
        return str(v).strip().lower()


class SchoolAdminUpdate(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=200)
    is_active: bool | None = None


class SchoolLinks(BaseModel):
    school_ids: list[UUID] = Field(min_length=1)


class LinkedSchool(BaseModel):
    id: UUID
    name: str
    code: str


class SchoolAdminOut(BaseModel):
    id: UUID
    username: str
    full_name: str
    is_active: bool
    must_change_password: bool
    last_login_at: datetime | None
    schools: list[LinkedSchool]


class TemporaryPassword(BaseModel):
    """Shown once. The person must change it at first login."""

    user_id: UUID
    username: str
    temporary_password: str


class PlatformOverview(BaseModel):
    schools_active: int
    schools_suspended: int
    school_admins: int
    teachers: int
    parents: int
    students: int
