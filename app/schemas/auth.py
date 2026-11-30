from uuid import UUID

from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=200)


class SchoolChoice(BaseModel):
    school_id: UUID
    school_name: str
    roles: list[str]


class MeResponse(BaseModel):
    id: UUID
    username: str
    full_name: str
    is_master_admin: bool
    must_change_password: bool
    school_id: UUID | None
    school_name: str | None
    roles: list[str]
    schools: list[SchoolChoice]  # every school this user can switch to


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    me: MeResponse


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=8, max_length=200)


class SwitchSchoolRequest(BaseModel):
    school_id: UUID
