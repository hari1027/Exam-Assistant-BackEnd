"""exam marks: marks entered by subject teachers; maximum marks for exams without a pattern

Revision ID: d2f6a9c3e1b7
Revises: c5e8f1a2b3d4
"""

import sqlalchemy as sa

from alembic import op
from app.core.config import settings

revision = "d2f6a9c3e1b7"
down_revision = "c5e8f1a2b3d4"
branch_labels = None
depends_on = None

ROLE = settings.app_db_role
BYPASS = "current_setting('app.bypass_rls', true) = 'on'"
THIS_SCHOOL = "nullif(current_setting('app.school_id', true), '')::uuid"


def upgrade() -> None:
    op.add_column("exams", sa.Column("max_marks", sa.SmallInteger(), nullable=True))
    op.create_table(
        "exam_marks",
        sa.Column("exam_id", sa.Uuid(), nullable=False),
        sa.Column("student_id", sa.Uuid(), nullable=False),
        sa.Column("section_id", sa.Uuid(), nullable=False),
        sa.Column("marks", sa.Numeric(5, 1), nullable=True),
        sa.Column("absent", sa.Boolean(), nullable=False),
        sa.Column("entered_by", sa.Uuid(), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("school_id", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "(absent AND marks IS NULL) OR (NOT absent AND marks IS NOT NULL AND marks >= 0)",
            name=op.f("ck_exam_marks_mark_or_absent"),
        ),
        sa.ForeignKeyConstraint(["exam_id"], ["exams.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["student_id"], ["students.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["section_id"], ["sections.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["entered_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["school_id"], ["schools.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("exam_id", "student_id"),
    )
    for column in ("exam_id", "student_id", "section_id", "school_id"):
        op.create_index(f"ix_exam_marks_{column}", "exam_marks", [column])

    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON exam_marks TO {ROLE}")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'anon') THEN
                REVOKE ALL ON exam_marks FROM anon;
            END IF;
            IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'authenticated') THEN
                REVOKE ALL ON exam_marks FROM authenticated;
            END IF;
        END $$;
    """)
    rule = f"{BYPASS} OR school_id = {THIS_SCHOOL}"
    op.execute("ALTER TABLE exam_marks ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE exam_marks FORCE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY tenant_isolation ON exam_marks USING ({rule}) WITH CHECK ({rule})")


def downgrade() -> None:
    op.drop_table("exam_marks")
    op.drop_column("exams", "max_marks")
