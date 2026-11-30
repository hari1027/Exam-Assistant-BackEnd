"""The Qdrant collection of textbook passages.

Each point is one passage (about 300-500 words) with its vector and a payload:
textbook, standard, subject, term, chapter and page. Searches are always
limited to one textbook and, optionally, chosen chapters.
"""

import uuid
from dataclasses import dataclass
from functools import lru_cache
from threading import Lock

from qdrant_client import QdrantClient, models

from app.core.config import settings
from app.library.embeddings import DIMENSIONS

_lock = Lock()  # the embedded (local) Qdrant mode is single-writer


@lru_cache
def get_client() -> QdrantClient:
    if settings.qdrant_url:
        client = QdrantClient(
            url=settings.qdrant_url, api_key=settings.qdrant_api_key or None, timeout=60
        )
    elif settings.qdrant_path == ":memory:":
        client = QdrantClient(":memory:")
    else:
        client = QdrantClient(path=settings.qdrant_path)
    _ensure_collection(client)
    return client


def _ensure_collection(client: QdrantClient) -> None:
    name = settings.qdrant_collection
    if not client.collection_exists(name):
        client.create_collection(
            name,
            vectors_config=models.VectorParams(size=DIMENSIONS, distance=models.Distance.COSINE),
        )
    if not settings.qdrant_url:
        return  # payload indexes only matter on a Qdrant server (Qdrant Cloud)
    for field in ("textbook_id", "chapter_id"):
        try:
            client.create_payload_index(name, field, models.PayloadSchemaType.KEYWORD)
        except Exception:
            pass  # already exists, or not supported by the local mode


@dataclass
class Passage:
    text: str
    textbook_id: str
    chapter_id: str
    chapter_number: int
    chapter_title: str
    page: int
    standard: int
    subject: str
    term: int
    kind: str = "lesson"  # "lesson" or "exercise" (book back); older passages have no kind


@dataclass
class Hit:
    score: float
    passage: Passage


def point_id(textbook_id: str, index: int) -> str:
    return str(uuid.uuid5(uuid.UUID(textbook_id), str(index)))


def replace_textbook(textbook_id: str, passages: list[Passage], vectors: list[list[float]]) -> None:
    """Removes a textbook's old passages and stores the new ones."""
    client = get_client()
    with _lock:
        delete_textbook(textbook_id, locked=True)
        batch = 128
        for start in range(0, len(passages), batch):
            client.upsert(
                settings.qdrant_collection,
                points=[
                    models.PointStruct(
                        id=point_id(textbook_id, start + i),
                        vector=vectors[start + i],
                        payload=p.__dict__,
                    )
                    for i, p in enumerate(passages[start : start + batch])
                ],
            )


def delete_textbook(textbook_id: str, locked: bool = False) -> None:
    def run():
        get_client().delete(
            settings.qdrant_collection,
            points_selector=models.FilterSelector(
                filter=models.Filter(
                    must=[
                        models.FieldCondition(
                            key="textbook_id", match=models.MatchValue(value=textbook_id)
                        )
                    ]
                )
            ),
        )

    if locked:
        run()
    else:
        with _lock:
            run()


def search(
    vector: list[float], textbook_id: str, chapter_ids: list[str] | None, limit: int = 6
) -> list[Hit]:
    must = [models.FieldCondition(key="textbook_id", match=models.MatchValue(value=textbook_id))]
    if chapter_ids:
        must.append(models.FieldCondition(key="chapter_id", match=models.MatchAny(any=chapter_ids)))
    with _lock:
        result = get_client().query_points(
            settings.qdrant_collection,
            query=vector,
            query_filter=models.Filter(must=must),
            limit=limit,
            with_payload=True,
        )
    return [Hit(score=p.score, passage=Passage(**p.payload)) for p in result.points]


def chapter_passages(
    textbook_id: str, chapter_ids: list[str], limit: int = 14, kind: str | None = None
) -> list[Hit]:
    """Passages from whole chapters, in page order, spread evenly across them.

    Used for tasks about a whole chapter ("make 5 questions from chapter 1",
    "summarise unit 2"), where similarity to the request would pick poorly.
    """
    must = [
        models.FieldCondition(key="textbook_id", match=models.MatchValue(value=textbook_id)),
        models.FieldCondition(key="chapter_id", match=models.MatchAny(any=chapter_ids)),
    ]
    points, offset = [], None
    with _lock:
        while True:
            batch, offset = get_client().scroll(
                settings.qdrant_collection,
                scroll_filter=models.Filter(must=must),
                limit=256,
                offset=offset,
                with_payload=True,
                with_vectors=False,
            )
            points.extend(batch)
            if offset is None or len(points) >= 2000:
                break
    passages = sorted(
        (Passage(**p.payload) for p in points), key=lambda p: (p.chapter_number, p.page)
    )
    if kind:  # "lesson" or "exercise" (older passages without a kind count as lesson)
        passages = [p for p in passages if (p.kind or "lesson") == kind]
    if len(passages) > limit:  # an even spread: beginning, middle and end of the chapter
        step = len(passages) / limit
        passages = [passages[int(i * step)] for i in range(limit)]
    return [Hit(score=1.0, passage=p) for p in passages]
