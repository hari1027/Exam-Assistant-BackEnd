"""Master admin (app owner) endpoints: schools and school admin accounts only.

These run on a platform session because they work across schools, but they
never return students, papers or marks.
"""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, status
from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from app.core.deps import MasterAdmin, PlatformDb, client_ip
from app.core.pagination import Page, Paging, like, paginate
from app.core.security import hash_password, temporary_password
from app.models import School, SchoolMembership, Student, User
from app.schemas.admin import (
    LinkedSchool,
    PlatformOverview,
    SchoolAdminIn,
    SchoolAdminOut,
    SchoolAdminUpdate,
    SchoolIn,
    SchoolLinks,
    SchoolOut,
    SchoolUpdate,
    TemporaryPassword,
)
from app.services import audit
from app.services.auth import revoke_all, revoke_school_sessions

router = APIRouter(prefix="/admin", tags=["master admin"])


def _school_or_404(db: Session, school_id: UUID) -> School:
    school = db.get(School, school_id)
    if school is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "School not found.")
    return school


def _school_out(db: Session, s: School) -> SchoolOut:
    admins = db.scalar(
        select(func.count())
        .select_from(SchoolMembership)
        .where(
            SchoolMembership.school_id == s.id,
            SchoolMembership.role == "school_admin",
            SchoolMembership.is_active.is_(True),
        )
    )
    return SchoolOut(
        id=s.id,
        name=s.name,
        code=s.code,
        address=s.address,
        city=s.city,
        status=s.status,
        created_at=s.created_at,
        admin_count=admins or 0,
    )


@router.get("/overview", response_model=PlatformOverview)
def overview(_: MasterAdmin, db: PlatformDb):
    def schools(status_: str) -> int:
        return db.scalar(select(func.count()).select_from(School).where(School.status == status_))

    def role(r: str) -> int:
        return db.scalar(
            select(func.count(func.distinct(SchoolMembership.user_id))).where(
                SchoolMembership.role == r, SchoolMembership.is_active.is_(True)
            )
        )

    return PlatformOverview(
        schools_active=schools("active"),
        schools_suspended=schools("suspended"),
        school_admins=role("school_admin"),
        teachers=role("teacher"),
        parents=role("parent"),
        students=db.scalar(
            select(func.count()).select_from(Student).where(Student.status == "active")
        ),
    )


@router.get("/schools", response_model=Page[SchoolOut])
def list_schools(
    _: MasterAdmin,
    db: PlatformDb,
    paging: Paging,
    q: str = "",
    status_: Literal["active", "suspended", ""] = Query("", alias="status"),
):
    query = select(School)
    if q.strip():
        pattern = like(q)
        query = query.where(
            or_(School.name.ilike(pattern), School.code.ilike(pattern), School.city.ilike(pattern))
        )
    if status_:
        query = query.where(School.status == status_)
    return paginate(db, query.order_by(School.name), paging, lambda s: _school_out(db, s))


@router.get("/schools/options", response_model=list[LinkedSchool])
def school_options(_: MasterAdmin, db: PlatformDb):
    """Every school, for pickers (not a table)."""
    return [
        LinkedSchool(id=s.id, name=s.name, code=s.code)
        for s in db.scalars(select(School).order_by(School.name))
    ]


@router.post("/schools", response_model=SchoolOut, status_code=201)
def create_school(body: SchoolIn, admin: MasterAdmin, request: Request, db: PlatformDb):
    if db.scalar(select(School).where(School.code == body.code)):
        raise HTTPException(status.HTTP_409_CONFLICT, f"School code {body.code} is already used.")
    school = School(**body.model_dump())
    db.add(school)
    db.flush()
    audit.record(
        db,
        action="school.create",
        entity_type="school",
        entity_id=school.id,
        actor_id=admin.id,
        after=body.model_dump(),
        ip=client_ip(request),
    )
    db.commit()
    return _school_out(db, school)


@router.patch("/schools/{school_id}", response_model=SchoolOut)
def update_school(
    school_id: UUID, body: SchoolUpdate, admin: MasterAdmin, request: Request, db: PlatformDb
):
    school = _school_or_404(db, school_id)
    changes = body.model_dump(exclude_none=True)
    before = {k: getattr(school, k) for k in changes}
    for key, value in changes.items():
        setattr(school, key, value)
    audit.record(
        db,
        action="school.update",
        entity_type="school",
        entity_id=school.id,
        actor_id=admin.id,
        before=before,
        after=changes,
        ip=client_ip(request),
    )
    db.commit()
    return _school_out(db, school)


def _set_status(
    db: Session, admin, request: Request, school_id: UUID, new_status: str
) -> SchoolOut:
    school = _school_or_404(db, school_id)
    old = school.status
    school.status = new_status
    if new_status == "suspended":
        revoke_school_sessions(db, school.id)  # everyone in the school is signed out
    audit.record(
        db,
        action=f"school.{'suspend' if new_status == 'suspended' else 'reactivate'}",
        entity_type="school",
        entity_id=school.id,
        actor_id=admin.id,
        before={"status": old},
        after={"status": new_status},
        ip=client_ip(request),
    )
    db.commit()
    return _school_out(db, school)


@router.post("/schools/{school_id}/suspend", response_model=SchoolOut)
def suspend_school(school_id: UUID, admin: MasterAdmin, request: Request, db: PlatformDb):
    return _set_status(db, admin, request, school_id, "suspended")


@router.post("/schools/{school_id}/reactivate", response_model=SchoolOut)
def reactivate_school(school_id: UUID, admin: MasterAdmin, request: Request, db: PlatformDb):
    return _set_status(db, admin, request, school_id, "active")


# ------------------------------------------------------------------ school admins


def _admin_out(db: Session, user: User) -> SchoolAdminOut:
    schools = db.scalars(
        select(School)
        .join(SchoolMembership)
        .where(
            SchoolMembership.user_id == user.id,
            SchoolMembership.role == "school_admin",
            SchoolMembership.is_active.is_(True),
        )
        .order_by(School.name)
    )
    return SchoolAdminOut(
        id=user.id,
        username=user.username,
        full_name=user.full_name,
        is_active=user.is_active,
        must_change_password=user.must_change_password,
        last_login_at=user.last_login_at,
        schools=[LinkedSchool(id=s.id, name=s.name, code=s.code) for s in schools],
    )


def _school_admin_or_404(db: Session, user_id: UUID) -> User:
    user = db.get(User, user_id)
    is_admin = user and db.scalar(
        select(SchoolMembership).where(
            SchoolMembership.user_id == user_id, SchoolMembership.role == "school_admin"
        )
    )
    if not is_admin:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "School admin not found.")
    return user


def _check_schools(db: Session, school_ids: list[UUID]) -> None:
    found = set(db.scalars(select(School.id).where(School.id.in_(school_ids))))
    if missing := set(school_ids) - found:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, f"Unknown school ids: {sorted(map(str, missing))}"
        )


@router.get("/school-admins", response_model=Page[SchoolAdminOut])
def list_school_admins(
    _: MasterAdmin,
    db: PlatformDb,
    paging: Paging,
    q: str = "",
    school_id: UUID | None = None,
    status_: Literal["active", "disabled", ""] = Query("", alias="status"),
):
    admin_of = select(SchoolMembership.id).where(
        SchoolMembership.user_id == User.id, SchoolMembership.role == "school_admin"
    )
    if school_id:
        admin_of = admin_of.where(
            SchoolMembership.school_id == school_id, SchoolMembership.is_active.is_(True)
        )
    query = select(User).where(exists(admin_of))
    if q.strip():
        pattern = like(q)
        query = query.where(or_(User.full_name.ilike(pattern), User.username.ilike(pattern)))
    if status_:
        query = query.where(User.is_active.is_(status_ == "active"))
    return paginate(db, query.order_by(User.full_name), paging, lambda u: _admin_out(db, u))


@router.post("/school-admins", response_model=TemporaryPassword, status_code=201)
def create_school_admin(body: SchoolAdminIn, admin: MasterAdmin, request: Request, db: PlatformDb):
    if db.scalar(select(User).where(User.username == body.username)):
        raise HTTPException(status.HTTP_409_CONFLICT, f"Username {body.username} is taken.")
    _check_schools(db, body.school_ids)
    password = temporary_password()
    user = User(
        username=body.username,
        full_name=body.full_name,
        password_hash=hash_password(password),
        must_change_password=True,
    )
    db.add(user)
    db.flush()
    for sid in set(body.school_ids):
        db.add(SchoolMembership(user_id=user.id, school_id=sid, role="school_admin"))
        audit.record(
            db,
            action="school_admin.create",
            entity_type="user",
            entity_id=user.id,
            actor_id=admin.id,
            school_id=sid,
            after={"username": user.username, "full_name": user.full_name},
            ip=client_ip(request),
        )
    db.commit()
    return TemporaryPassword(user_id=user.id, username=user.username, temporary_password=password)


@router.patch("/school-admins/{user_id}", response_model=SchoolAdminOut)
def update_school_admin(
    user_id: UUID, body: SchoolAdminUpdate, admin: MasterAdmin, request: Request, db: PlatformDb
):
    user = _school_admin_or_404(db, user_id)
    changes = body.model_dump(exclude_none=True)
    before = {k: getattr(user, k) for k in changes}
    for key, value in changes.items():
        setattr(user, key, value)
    if changes.get("is_active") is False:
        revoke_all(db, user.id)
    audit.record(
        db,
        action="school_admin.update",
        entity_type="user",
        entity_id=user.id,
        actor_id=admin.id,
        before=before,
        after=changes,
        ip=client_ip(request),
    )
    db.commit()
    return _admin_out(db, user)


@router.put("/school-admins/{user_id}/schools", response_model=SchoolAdminOut)
def set_admin_schools(
    user_id: UUID, body: SchoolLinks, admin: MasterAdmin, request: Request, db: PlatformDb
):
    user = _school_admin_or_404(db, user_id)
    _check_schools(db, body.school_ids)
    wanted = set(body.school_ids)
    current = {
        m.school_id: m
        for m in db.scalars(
            select(SchoolMembership).where(
                SchoolMembership.user_id == user.id, SchoolMembership.role == "school_admin"
            )
        )
    }
    for sid, membership in current.items():
        membership.is_active = sid in wanted
    for sid in wanted - current.keys():
        db.add(SchoolMembership(user_id=user.id, school_id=sid, role="school_admin"))
    audit.record(
        db,
        action="school_admin.set_schools",
        entity_type="user",
        entity_id=user.id,
        actor_id=admin.id,
        before={"schools": sorted(str(s) for s, m in current.items() if m.is_active)},
        after={"schools": sorted(map(str, wanted))},
        ip=client_ip(request),
    )
    db.commit()
    return _admin_out(db, user)


@router.post("/school-admins/{user_id}/reset-password", response_model=TemporaryPassword)
def reset_admin_password(user_id: UUID, admin: MasterAdmin, request: Request, db: PlatformDb):
    user = _school_admin_or_404(db, user_id)
    password = temporary_password()
    user.password_hash, user.must_change_password = hash_password(password), True
    user.failed_logins, user.locked_until = 0, None
    revoke_all(db, user.id)
    audit.record(
        db,
        action="school_admin.reset_password",
        entity_type="user",
        entity_id=user.id,
        actor_id=admin.id,
        ip=client_ip(request),
    )
    db.commit()
    return TemporaryPassword(user_id=user.id, username=user.username, temporary_password=password)
