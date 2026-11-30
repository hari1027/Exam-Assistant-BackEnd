"""Command-line setup tasks.

uv run python -m app.cli set-app-password      # once per database
uv run python -m app.cli create-master-admin   # once: your own account
"""

import argparse
import getpass
import sys

from sqlalchemy import create_engine, select, text

from app.core.config import settings
from app.core.database import platform_session
from app.core.security import hash_password, password_problem
from app.models import User


def set_app_password() -> None:
    """Lets the limited app_user role log in, with a password you choose.
    Runs as the database owner (MIGRATION_DATABASE_URL)."""
    if not settings.migration_database_url:
        sys.exit("Set MIGRATION_DATABASE_URL in .env (the owner connection) first.")
    password = getpass.getpass(f"New password for the {settings.app_db_role} database role: ")
    if len(password) < 16 or not password.isalnum():
        sys.exit("Use at least 16 letters and digits (no symbols, so the URL stays valid).")
    engine = create_engine(settings.migration_database_url)
    with engine.begin() as conn:
        conn.execute(text(f"ALTER ROLE {settings.app_db_role} LOGIN PASSWORD '{password}'"))
    print(f"Done. Put this password in DATABASE_URL (user {settings.app_db_role}) in .env.")


def create_master_admin() -> None:
    username = input("Master admin username: ").strip().lower()
    full_name = input("Your full name: ").strip()
    password = getpass.getpass("Password: ")
    if problem := password_problem(password):
        sys.exit(problem)
    if getpass.getpass("Repeat password: ") != password:
        sys.exit("Passwords do not match.")
    with platform_session() as db:
        if db.scalar(select(User).where(User.username == username)):
            sys.exit(f"User '{username}' already exists.")
        db.add(
            User(
                username=username,
                full_name=full_name,
                password_hash=hash_password(password),
                is_master_admin=True,
                must_change_password=False,
            )
        )
        db.commit()
    print(f"Master admin '{username}' created. You can now log in.")


def main() -> None:
    parser = argparse.ArgumentParser(prog="app.cli")
    parser.add_argument("command", choices=["set-app-password", "create-master-admin"])
    command = parser.parse_args().command
    {"set-app-password": set_app_password, "create-master-admin": create_master_admin}[command]()


if __name__ == "__main__":
    main()
