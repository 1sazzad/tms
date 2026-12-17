from collections.abc import Iterator
from unicodedata import category, combining

from sqlalchemy.orm import Session

from app.core.config import (
    DEFAULT_KNOWLEDGE_CHUNK_OVERLAP,
    DEFAULT_KNOWLEDGE_CHUNK_SIZE,
    settings,
)
from app.models.knowledge import KnowledgeDocument
from app.repositories import knowledge as repository
from app.services.exceptions import NotFoundError, ValidationError


MAX_CHUNKS = 2_000
MAX_EMITTED_CODE_POINTS = 3_000_000


def chunk_text(
    content: str,
    *,
    chunk_size: int = DEFAULT_KNOWLEDGE_CHUNK_SIZE,
    overlap: int = DEFAULT_KNOWLEDGE_CHUNK_OVERLAP,
) -> Iterator[str]:
    """Return an iterator of exact source slices measured in Unicode code points."""
    if type(chunk_size) is not int or chunk_size <= 0:
        raise ValidationError("Chunk size must be a positive integer")
    if type(overlap) is not int or not 0 <= overlap <= chunk_size // 2:
        raise ValidationError("Chunk overlap must be nonnegative and at most half the chunk size")
    _validate_text(content, "Content")
    return _iter_chunks(content, chunk_size, overlap)


def _iter_chunks(content: str, chunk_size: int, overlap: int) -> Iterator[str]:
    start = 0
    minimum_stride = max(1, (chunk_size - overlap) // 2)
    total = 0
    for count in range(1, MAX_CHUNKS + 1):
        end = min(start + chunk_size, len(content))
        if end < len(content):
            end = _preferred_end(content, end, start + overlap + minimum_stride, overlap)
        total += end - start
        if total > MAX_EMITTED_CODE_POINTS:
            raise ValidationError(f"Document exceeds {MAX_EMITTED_CODE_POINTS:,} emitted code points")
        yield content[start:end]
        if end == len(content):
            return
        start = end - overlap
    raise ValidationError(f"Document exceeds {MAX_CHUNKS:,} chunks")


def _preferred_end(content: str, limit: int, earliest: int, overlap: int) -> int:
    safe_end = None
    safe_pair = None
    for boundary in range(limit, earliest - 1, -1):
        if not _safe_boundary(content, boundary):
            continue
        if safe_end is None:
            safe_end = boundary
        if not _safe_boundary(content, boundary - overlap):
            continue
        if safe_pair is None:
            safe_pair = boundary
        character = content[boundary - 1]
        if character.isspace() or character in ".!?।॥…":
            return boundary
    return safe_pair or safe_end or limit


def _safe_boundary(content: str, boundary: int) -> bool:
    before, after = content[boundary - 1], content[boundary]
    return (
        not category(after).startswith("M")
        and not 0x1F3FB <= ord(after) <= 0x1F3FF
        and before not in "\u200c\u200d"
        and after not in "\u200c\u200d"
        and combining(before) != 9  # Virama can link a following consonant.
    )


def _validate_text(value: str, field: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field} must be nonblank text")
    if "\x00" in value:
        raise ValidationError(f"{field} must not contain null characters")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise ValidationError(f"{field} must be valid Unicode text") from error


def _prepare_document(title: str, content: str) -> tuple[str, tuple[str, ...]]:
    _validate_text(title, "Title")
    title = title.strip()
    if len(title) > 200:
        raise ValidationError("Title exceeds 200 characters")
    maximum = settings.KNOWLEDGE_MAX_DOCUMENT_CHARS
    if isinstance(content, str) and len(content) > maximum:
        raise ValidationError(f"Content exceeds {maximum} characters")
    chunks = tuple(
        chunk_text(
            content,
            chunk_size=settings.KNOWLEDGE_CHUNK_SIZE,
            overlap=settings.KNOWLEDGE_CHUNK_OVERLAP,
        )
    )
    return title, chunks


def _validate_id(document_id: int) -> None:
    if type(document_id) is not int or not 0 < document_id <= 2**63 - 1:
        raise ValidationError("Document ID must be a positive SQLite integer")


def _get_document(db: Session, document_id: int) -> KnowledgeDocument:
    document = repository.get_document(db, document_id, refresh=True)
    if document is None:
        raise NotFoundError("Knowledge document not found")
    return document


def _store_chunks(db: Session, document_id: int, chunks: tuple[str, ...]) -> None:
    for index, content in enumerate(chunks):
        repository.create_chunk(db, document_id=document_id, chunk_index=index, content=content)


def create_document(db: Session, *, title: str, content: str) -> KnowledgeDocument:
    title, chunks = _prepare_document(title, content)
    with db.begin():
        document = repository.create_document(db, title=title, content=content)
        _store_chunks(db, document.id, chunks)
        return document


def get_document(db: Session, document_id: int) -> KnowledgeDocument:
    _validate_id(document_id)
    with db.begin():
        return _get_document(db, document_id)


def update_document(
    db: Session, document_id: int, *, title: str, content: str
) -> KnowledgeDocument:
    _validate_id(document_id)
    title, chunks = _prepare_document(title, content)
    with db.begin():
        # Acquire SQLite's write lock before reading the document to replace.
        repository.delete_chunks(db, document_id)
        document = _get_document(db, document_id)
        repository.update_document(db, document, title=title, content=content)
        _store_chunks(db, document_id, chunks)
        return document


def delete_document(db: Session, document_id: int) -> None:
    _validate_id(document_id)
    with db.begin():
        if not repository.delete_document_by_id(db, document_id):
            raise NotFoundError("Knowledge document not found")
