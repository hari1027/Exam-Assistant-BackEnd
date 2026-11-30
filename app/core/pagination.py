"""Server-side search, filters and pagination, shared by every list endpoint."""

from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, Query
from pydantic import BaseModel
from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session


class Page[T](BaseModel):
    items: list[T]
    total: int  # rows matching the search and filters
    page: int
    page_size: int
    pages: int


class PageParams(BaseModel):
    page: int
    page_size: int


def _page_params(
    page: int = Query(1, ge=1), page_size: int = Query(10, ge=1, le=100)
) -> PageParams:
    return PageParams(page=page, page_size=page_size)


Paging = Annotated[PageParams, Depends(_page_params)]


def like(text: str) -> str:
    """A safe ILIKE pattern: % and _ typed by the user are matched literally."""
    escaped = text.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def paginate(db: Session, query: Select, params: PageParams, to_item: Callable) -> Page:
    total = db.scalar(select(func.count()).select_from(query.order_by(None).subquery())) or 0
    pages = max(1, -(-total // params.page_size))
    page = min(params.page, pages)  # asking past the end shows the last page
    rows = db.execute(query.limit(params.page_size).offset((page - 1) * params.page_size))
    rows = rows.scalars().all() if len(query.column_descriptions) == 1 else rows.all()
    return Page(
        items=[to_item(r) for r in rows],
        total=total,
        page=page,
        page_size=params.page_size,
        pages=pages,
    )
