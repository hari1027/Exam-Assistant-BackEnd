"""Login and session endpoints.

The refresh token lives in an httpOnly cookie that JavaScript cannot read, scoped
to /api/auth. Cookie-based endpoints also require the X-Requested-With header,
which a cross-site form cannot send: a second guard against request forgery.
"""

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from app.core.config import settings
from app.core.deps import AnyUser, PlatformDb, client_ip
from app.core.ratelimit import RateLimiter
from app.models import School, User
from app.schemas.auth import (
    ChangePasswordRequest,
    LoginRequest,
    MeResponse,
    SchoolChoice,
    SwitchSchoolRequest,
    TokenResponse,
)
from app.services import auth as auth_service
from app.services.auth import AuthError, SessionTokens

COOKIE = "ea_refresh"
login_limiter = RateLimiter(settings.login_rate_per_ip, window_seconds=300)


def require_fetch_header(request: Request) -> None:
    if request.headers.get("x-requested-with") != "fetch":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Missing request header.")


router = APIRouter(prefix="/auth", tags=["auth"])


def _set_cookie(response: Response, raw: str) -> None:
    response.set_cookie(
        COOKIE,
        raw,
        max_age=settings.refresh_token_days * 86400,
        httponly=True,
        secure=settings.is_production,
        samesite="strict",
        path="/api/auth",
    )


def _clear_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE, path="/api/auth")


def build_me(db, user: User, school_id) -> MeResponse:
    memberships = auth_service.active_memberships(db, user.id)
    schools: dict = {}
    for m in memberships:
        schools.setdefault(
            m.school_id, SchoolChoice(school_id=m.school_id, school_name=m.school.name, roles=[])
        )
        schools[m.school_id].roles.append(m.role)
    current = schools.get(school_id)
    return MeResponse(
        id=user.id,
        username=user.username,
        full_name=user.full_name,
        is_master_admin=user.is_master_admin,
        must_change_password=user.must_change_password,
        school_id=school_id,
        school_name=current.school_name if current else None,
        roles=sorted(current.roles) if current else [],
        schools=list(schools.values()),
    )


def _token_response(db, response: Response, tokens: SessionTokens) -> TokenResponse:
    _set_cookie(response, tokens.refresh_token)
    return TokenResponse(
        access_token=tokens.access_token, me=build_me(db, tokens.user, tokens.school_id)
    )


def _raise(err: AuthError) -> None:
    raise HTTPException(err.status, err.message) from err


@router.post("/login", response_model=TokenResponse)
def login(body: LoginRequest, request: Request, response: Response, db: PlatformDb):
    if not login_limiter.allow(client_ip(request)):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many login attempts from this network. Wait a few minutes.",
        )
    try:
        tokens = auth_service.login(
            db,
            body.username,
            body.password,
            user_agent=request.headers.get("user-agent", ""),
            ip=client_ip(request),
        )
    except AuthError as err:
        _raise(err)
    return _token_response(db, response, tokens)


@router.post("/refresh", response_model=TokenResponse, dependencies=[Depends(require_fetch_header)])
def refresh(request: Request, response: Response, db: PlatformDb):
    try:
        tokens = auth_service.refresh(
            db, request.cookies.get(COOKIE, ""), user_agent=request.headers.get("user-agent", "")
        )
    except AuthError as err:
        _clear_cookie(response)
        raise HTTPException(err.status, err.message, headers=dict(response.headers)) from err
    return _token_response(db, response, tokens)


@router.post("/logout", status_code=204, dependencies=[Depends(require_fetch_header)])
def logout(request: Request, response: Response, db: PlatformDb, everywhere: bool = False):
    auth_service.logout(db, request.cookies.get(COOKIE, ""), everywhere=everywhere)
    _clear_cookie(response)


@router.get("/me", response_model=MeResponse)
def me(user: AnyUser, db: PlatformDb):
    return build_me(db, db.get(User, user.id), user.school_id)


@router.post("/change-password", response_model=TokenResponse)
def change_password(
    body: ChangePasswordRequest, user: AnyUser, request: Request, response: Response, db: PlatformDb
):
    try:
        tokens = auth_service.change_password(
            db,
            user.id,
            body.current_password,
            body.new_password,
            school_id=user.school_id,
            user_agent=request.headers.get("user-agent", ""),
        )
    except AuthError as err:
        _raise(err)
    return _token_response(db, response, tokens)


@router.post(
    "/switch-school", response_model=TokenResponse, dependencies=[Depends(require_fetch_header)]
)
def switch_school(body: SwitchSchoolRequest, user: AnyUser, request: Request, db: PlatformDb):
    if db.get(School, body.school_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "School not found.")
    try:
        access = auth_service.switch_school(
            db, user.id, request.cookies.get(COOKIE, ""), body.school_id
        )
    except AuthError as err:
        _raise(err)
    return TokenResponse(
        access_token=access, me=build_me(db, db.get(User, user.id), body.school_id)
    )
