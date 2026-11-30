"""book shares: the percentage of an exam's marks taken from each book

Existing exams get their books at equal shares (one book = 100 %), so nothing changes
for them.

Revision ID: b7c4d2e9a1f3
Revises: feda77707804
"""

import json

import sqlalchemy as sa

from alembic import op

revision = "b7c4d2e9a1f3"
down_revision = "feda77707804"
branch_labels = None
depends_on = None


def equal_shares(book_ids: list) -> list:
    if not book_ids:
        return []
    base, extra = divmod(100, len(book_ids))
    return [
        {"textbook_id": str(b), "percent": base + (1 if i < extra else 0)}
        for i, b in enumerate(book_ids)
    ]


def upgrade() -> None:
    op.add_column("exams", sa.Column("book_shares", sa.JSON(), nullable=False, server_default="[]"))
    conn = op.get_bind()
    conn.execute(sa.text("SET LOCAL app.bypass_rls = 'on'"))  # existing rows of every school
    rows = conn.execute(sa.text("SELECT id, textbook_ids FROM exams")).fetchall()
    for exam_id, books in rows:
        books = books if isinstance(books, list) else json.loads(books or "[]")
        conn.execute(
            sa.text("UPDATE exams SET book_shares = CAST(:shares AS JSON) WHERE id = :id"),
            {"shares": json.dumps(equal_shares(books)), "id": exam_id},
        )


def downgrade() -> None:
    op.drop_column("exams", "book_shares")
