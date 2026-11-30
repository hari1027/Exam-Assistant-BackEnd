"""Database engine, sessions, and the hook that makes row-level security work.

Every school-owned table has a PostgreSQL row-level security (RLS) policy that
only shows rows whose school_id matches the setting `app.school_id`. The app
sets that setting at the start of every transaction, from `session.info`:

- school_session(school_id): sees one school's rows only.
- platform_session(): sees everything. Used only by login and master-admin
  code paths, never by school endpoints.
"""

from collections.abc import Generator
from uuid import UUID

from sqlalchemy import MetaData, create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings

# Predictable constraint names make migrations reliable.
NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Every table model inherits from this, so Alembic can find them all."""

    metadata = MetaData(naming_convention=NAMING)


def _engine_options(url: str) -> dict:
    if url.startswith("sqlite"):
        return {"connect_args": {"check_same_thread": False}}
    # pool_pre_ping replaces connections that the free host closed while idle.
    return {"pool_pre_ping": True, "pool_size": 5, "max_overflow": 5, "pool_recycle": 300}


engine = create_engine(settings.database_url, **_engine_options(settings.database_url))
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


@event.listens_for(SessionLocal, "after_begin")
def _apply_tenant_scope(session: Session, transaction, connection) -> None:
    """Runs at the start of EVERY transaction, including after each commit."""
    if connection.dialect.name != "postgresql":
        return
    school_id = session.info.get("school_id")
    bypass = "on" if session.info.get("bypass_rls") else "off"
    connection.execute(
        text(
            "SELECT set_config('app.school_id', :sid, true), "
            "set_config('app.bypass_rls', :bp, true)"
        ),
        {"sid": str(school_id) if school_id else "", "bp": bypass},
    )


def school_session(school_id: UUID) -> Session:
    db = SessionLocal()
    db.info["school_id"] = school_id
    return db


def platform_session() -> Session:
    db = SessionLocal()
    db.info["bypass_rls"] = True
    return db


def get_platform_db() -> Generator[Session, None, None]:
    db = platform_session()
    try:
        yield db
    finally:
        db.close()


def get_db() -> Generator[Session, None, None]:
    """An unscoped session: sees no school data at all. Used by /health."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def check_rls_safety() -> str | None:
    """Returns a warning if the app's database role would skip row-level security."""
    if not settings.database_url.startswith("postgresql"):
        return None
    try:
        with engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT rolname, rolsuper, rolbypassrls FROM pg_roles "
                    "WHERE rolname = current_user"
                )
            ).one()
    except Exception as exc:
        return f"could not check the database role ({type(exc).__name__})"
    if row.rolsuper or row.rolbypassrls:
        return (
            f"the app connects as '{row.rolname}', which bypasses row-level security. "
            "Use the app_user role in DATABASE_URL."
        )
    return None
