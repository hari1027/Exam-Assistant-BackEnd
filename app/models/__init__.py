"""Import every model here so Alembic's autogenerate can see all tables."""

from app.core.database import Base  # noqa: F401
from app.models.audit import AuditLog  # noqa: F401
from app.models.chat import ChatMessage, ChatThread  # noqa: F401
from app.models.exams import (  # noqa: F401
    Exam,
    ExamPattern,
    PaperMessage,
    PaperQuestion,
    PaperRevision,
    QuestionPaper,
)
from app.models.library import Chapter, Job, Textbook  # noqa: F401
from app.models.platform import RefreshToken, School, SchoolMembership, User  # noqa: F401
from app.models.school import (  # noqa: F401
    AcademicYear,
    ClassTeacherAssignment,
    Section,
    Student,
    Subject,
    TeachingAssignment,
)

# Tables whose rows belong to one school, isolated by row-level security.
SCHOOL_OWNED_TABLES = [
    "school_memberships",
    "academic_years",
    "sections",
    "subjects",
    "students",
    "teaching_assignments",
    "class_teacher_assignments",
    "chat_threads",
    "chat_messages",
    "exam_patterns",
    "exams",
    "question_papers",
    "paper_questions",
    "paper_revisions",
    "paper_messages",
]
from app.models.marks import ExamMark  # noqa: F401, E402
