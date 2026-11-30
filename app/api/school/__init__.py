"""School endpoints (/api/school/...). Every one reads and writes through
SchoolDb, a session that can only see the caller's own school."""

from fastapi import APIRouter

from app.api.school import (
    activity,
    analytics,
    exams,
    library,
    marks,
    papers,
    setup,
    staff,
    students,
)

router = APIRouter(prefix="/school")
for module in (setup, staff, students, activity, library, exams, papers, marks, analytics):
    router.include_router(module.router)
