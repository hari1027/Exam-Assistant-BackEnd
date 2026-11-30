"""Teachers: the textbooks for their subjects, and the book chatbot.

A teacher may use a textbook whose standard and subject match a subject they
teach this year (for example "Science" in a Standard 7 class). Conversations
are private to each teacher.
"""

import json
import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select

from app.ai.llm import QuotaExhausted, stream_text
from app.core.database import school_session
from app.core.deps import SchoolDb, Teacher
from app.core.pagination import Page, Paging, paginate
from app.core.ratelimit import RateLimiter
from app.library.assistant import STREAM_SYSTEM, answer_question, prepare_answer, thread_title
from app.library.planner import ChapterInfo
from app.models import ChatMessage, ChatThread, Section, Subject, TeachingAssignment, Textbook
from app.schemas.library import (
    ChapterOut,
    Exchange,
    LibraryBook,
    MessageOut,
    QuestionIn,
    ThreadDetail,
    ThreadIn,
    ThreadOut,
)
from app.services.access import current_year

router = APIRouter(tags=["book chatbot"])
log = logging.getLogger("exam_assistant.chat")
question_limiter = RateLimiter(limit=40, window_seconds=600)  # per teacher


def _taught(db, user_id) -> set[tuple[int, str]]:
    """(standard, subject name in lowercase) pairs this teacher teaches this year."""
    year = current_year(db)
    if year is None:
        return set()
    rows = db.execute(
        select(Subject.standard, Subject.name)
        .join(TeachingAssignment, TeachingAssignment.subject_id == Subject.id)
        .join(Section, TeachingAssignment.section_id == Section.id)
        .where(TeachingAssignment.teacher_user_id == user_id, Section.academic_year_id == year.id)
    ).all()
    return {(std, name.strip().lower()) for std, name in rows}


def _allowed_books(db, user_id) -> list[Textbook]:
    taught = _taught(db, user_id)
    if not taught:
        return []
    books = db.scalars(
        select(Textbook)
        .where(Textbook.status == "ready")
        .order_by(Textbook.standard, Textbook.subject, Textbook.term)
    )
    return [b for b in books if (b.standard, b.subject.strip().lower()) in taught]


def _book_for(db, user_id, textbook_id: UUID) -> Textbook:
    book = next((b for b in _allowed_books(db, user_id) if b.id == textbook_id), None)
    if book is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, "That book isn't available for the subjects you teach."
        )
    return book


def _chapter(c) -> ChapterOut:
    return ChapterOut(
        id=c.id,
        number=c.number,
        title=c.title,
        start_page=c.start_page,
        end_page=c.end_page,
        chunk_count=c.chunk_count,
        exercise_chunk_count=c.exercise_chunk_count,
    )


@router.get("/library/textbooks", response_model=list[LibraryBook])
def my_textbooks(user: Teacher, db: SchoolDb):
    return [
        LibraryBook(
            id=b.id,
            title=b.title,
            standard=b.standard,
            subject=b.subject,
            term=b.term,
            chapters=[_chapter(c) for c in b.chapters],
        )
        for b in _allowed_books(db, user.id)
    ]


@router.get("/library/textbooks/{textbook_id}/pages/{page}/image")
def page_image(textbook_id: UUID, page: int, user: Teacher, db: SchoolDb, width: int = 800):
    """A picture of a page, for teachers who teach this book's subject."""
    from app.api.library_admin import page_image_response

    return page_image_response(_book_for(db, user.id, textbook_id), page, width)


def _thread_out(db, t: ChatThread) -> ThreadOut:
    book = db.get(Textbook, t.textbook_id)
    labels = []
    if t.chapter_ids and book:
        by_id = {str(c.id): f"Chapter {c.number}: {c.title}" for c in book.chapters}
        labels = [by_id[c] for c in t.chapter_ids if c in by_id]
    return ThreadOut(
        id=t.id,
        title=t.title,
        textbook_id=t.textbook_id,
        textbook_title=book.title if book else "Removed book",
        chapter_ids=t.chapter_ids,
        chapter_labels=labels,
        created_at=t.created_at,
        updated_at=t.updated_at,
    )


def _message_out(m: ChatMessage) -> MessageOut:
    return MessageOut(
        id=m.id,
        role=m.role,
        content=m.content,
        citations=m.citations or [],
        created_at=m.created_at,
    )


def _own_thread(db, user_id, thread_id: UUID) -> ChatThread:
    thread = db.get(ChatThread, thread_id)
    if thread is None or thread.user_id != user_id:  # other teachers' chats stay private
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.")
    return thread


@router.get("/chat/threads", response_model=Page[ThreadOut])
def list_threads(user: Teacher, db: SchoolDb, paging: Paging):
    query = (
        select(ChatThread)
        .where(ChatThread.user_id == user.id)
        .order_by(ChatThread.updated_at.desc())
    )
    return paginate(db, query, paging, lambda t: _thread_out(db, t))


@router.post("/chat/threads", response_model=ThreadOut, status_code=201)
def start_thread(body: ThreadIn, user: Teacher, db: SchoolDb):
    book = _book_for(db, user.id, body.textbook_id)
    valid = {c.id for c in book.chapters}
    if unknown := [c for c in body.chapter_ids if c not in valid]:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"{len(unknown)} chosen chapters are not in this book.",
        )
    thread = ChatThread(
        school_id=user.school_id,
        user_id=user.id,
        textbook_id=book.id,
        chapter_ids=[str(c) for c in body.chapter_ids],
    )
    db.add(thread)
    db.commit()
    return _thread_out(db, thread)


@router.get("/chat/threads/{thread_id}", response_model=ThreadDetail)
def get_thread(thread_id: UUID, user: Teacher, db: SchoolDb):
    thread = _own_thread(db, user.id, thread_id)
    messages = db.scalars(
        select(ChatMessage)
        .where(ChatMessage.thread_id == thread.id)
        .order_by(ChatMessage.created_at)
    )
    return ThreadDetail(
        **_thread_out(db, thread).model_dump(), messages=[_message_out(m) for m in messages]
    )


@router.post("/chat/threads/{thread_id}/messages", response_model=Exchange)
def ask(thread_id: UUID, body: QuestionIn, user: Teacher, db: SchoolDb):
    thread = _own_thread(db, user.id, thread_id)
    book = _book_for(db, user.id, thread.textbook_id)  # still teaching this subject?
    if not question_limiter.allow(str(user.id)):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "That's a lot of questions in a short time. Please wait a few minutes.",
        )
    history = [
        {"role": m.role, "content": m.content}
        for m in db.scalars(
            select(ChatMessage)
            .where(ChatMessage.thread_id == thread.id)
            .order_by(ChatMessage.created_at)
        )
    ]
    chapters = [ChapterInfo(id=str(c.id), number=c.number, title=c.title) for c in book.chapters]
    try:
        result = answer_question(
            question=body.content.strip(),
            textbook_title=book.title,
            textbook_id=str(book.id),
            chapter_ids=thread.chapter_ids or None,
            history=history,
            chapters=chapters,
        )
    except QuotaExhausted as exc:
        log.warning("chat: no AI available: %s", exc)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, f"The AI assistant is unavailable right now. {exc}"
        ) from None
    except Exception as exc:  # searching or answering failed: say what happened
        log.exception("chat: answering failed")
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            f"The book assistant could not answer: {type(exc).__name__}: {str(exc)[:300]}",
        ) from None

    question = ChatMessage(
        school_id=user.school_id, thread_id=thread.id, role="user", content=body.content.strip()
    )
    db.add(question)
    db.flush()
    answer = ChatMessage(
        school_id=user.school_id,
        thread_id=thread.id,
        role="assistant",
        content=result.text,
        citations=result.citations,
    )
    db.add(answer)
    if not history:
        thread.title = thread_title(body.content)
    thread.updated_at = func.now()
    db.commit()
    return Exchange(
        question=_message_out(question), answer=_message_out(answer), found=result.found
    )


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event)}\n\n"


@router.post("/chat/threads/{thread_id}/messages/stream")
def ask_streaming(thread_id: UUID, body: QuestionIn, user: Teacher, db: SchoolDb):
    """Like asking, but the answer arrives word by word (Server-Sent Events):

    data: {"type": "delta", "text": "..."}       more of the answer
    data: {"type": "done", "exchange": {...}}     saved question and answer, with sources
    data: {"type": "error", "message": "..."}     nothing was saved
    """
    thread = _own_thread(db, user.id, thread_id)
    book = _book_for(db, user.id, thread.textbook_id)
    if not question_limiter.allow(str(user.id)):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "That's a lot of questions in a short time. Please wait a few minutes.",
        )
    history = [
        {"role": m.role, "content": m.content}
        for m in db.scalars(
            select(ChatMessage)
            .where(ChatMessage.thread_id == thread.id)
            .order_by(ChatMessage.created_at)
        )
    ]
    chapters = [ChapterInfo(id=str(c.id), number=c.number, title=c.title) for c in book.chapters]
    question_text = body.content.strip()
    try:  # searching happens now, before the answer starts streaming
        prepared = prepare_answer(
            question=question_text,
            textbook_title=book.title,
            textbook_id=str(book.id),
            chapter_ids=thread.chapter_ids or None,
            history=history,
            chapters=chapters,
        )
    except Exception as exc:
        log.exception("chat: preparing failed")
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, f"The book assistant could not search the book: {exc}"
        ) from None
    school_id, user_id, first = user.school_id, user.id, not history

    def events():
        pieces: list[str] = []
        try:
            for piece in stream_text(STREAM_SYSTEM, prepared.user):
                pieces.append(piece)
                yield _sse({"type": "delta", "text": piece})
        except QuotaExhausted as exc:
            yield _sse(
                {"type": "error", "message": f"The AI assistant is unavailable right now. {exc}"}
            )
            return
        except Exception as exc:
            log.exception("chat: streaming failed")
            yield _sse(
                {
                    "type": "error",
                    "message": f"The answer stopped: {type(exc).__name__}: {str(exc)[:200]}",
                }
            )
            return
        result = prepared.finish_text("".join(pieces))
        with school_session(school_id) as save:  # the request's session has closed by now
            current = save.get(ChatThread, thread_id)
            if current is None or current.user_id != user_id:
                yield _sse({"type": "error", "message": "The conversation was deleted."})
                return
            question = ChatMessage(
                school_id=school_id, thread_id=thread_id, role="user", content=question_text
            )
            save.add(question)
            save.flush()
            answer = ChatMessage(
                school_id=school_id,
                thread_id=thread_id,
                role="assistant",
                content=result.text,
                citations=result.citations,
            )
            save.add(answer)
            if first:
                current.title = thread_title(question_text)
            current.updated_at = func.now()
            save.commit()
            exchange = Exchange(
                question=_message_out(question), answer=_message_out(answer), found=result.found
            )
        yield _sse({"type": "done", "exchange": exchange.model_dump(mode="json")})

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.delete("/chat/threads/{thread_id}", status_code=204)
def delete_thread(thread_id: UUID, user: Teacher, db: SchoolDb):
    db.delete(_own_thread(db, user.id, thread_id))
    db.commit()
