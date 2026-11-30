"""standards 6 to 12: the database now allows Standards up to 12

The app accepts Standards 6 to 12. The database rule is widened to 1-12 (rather than
6-12) so that any rows a school created earlier for Standards 1-5 stay valid.

Revision ID: c5e8f1a2b3d4
Revises: b7c4d2e9a1f3
"""

from alembic import op

revision = "c5e8f1a2b3d4"
down_revision = "b7c4d2e9a1f3"
branch_labels = None
depends_on = None

TABLES = ("subjects", "sections", "textbooks", "exams")


def upgrade() -> None:
    for table in TABLES:
        op.drop_constraint(op.f(f"ck_{table}_standard"), table, type_="check")
        op.create_check_constraint(op.f(f"ck_{table}_standard"), table, "standard BETWEEN 1 AND 12")


def downgrade() -> None:
    for table in TABLES:
        op.drop_constraint(op.f(f"ck_{table}_standard"), table, type_="check")
        op.create_check_constraint(op.f(f"ck_{table}_standard"), table, "standard BETWEEN 1 AND 9")
