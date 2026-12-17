from collections.abc import Iterator
from unicodedata import category

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import MAX_KNOWLEDGE_TOP_K, settings
from app.repositories import knowledge as repository
from app.repositories.knowledge import KnowledgeMatch
from app.services.exceptions import ServiceError, ValidationError


MAX_QUERY_CODE_POINTS = 1_000
MAX_QUERY_TERMS = 32


def _search_terms(query: str) -> Iterator[str]:
    start = None
    for index, character in enumerate(query):
        kind = category(character)[0]
        if kind in ("L", "N"):
            if start is None:
                start = index
        elif start is not None and kind != "M" and character not in "\u200c\u200d":
            yield query[start:index]
            start = None
    if start is not None:
        yield query[start:]


def _match_query(query: str) -> str:
    if not isinstance(query, str):
        raise ValidationError("Search query must be text")
    if len(query) > MAX_QUERY_CODE_POINTS:
        raise ValidationError(f"Search query exceeds {MAX_QUERY_CODE_POINTS:,} code points")

    literals = []
    for term in _search_terms(query):
        if len(literals) == MAX_QUERY_TERMS:
            raise ValidationError(f"Search query exceeds {MAX_QUERY_TERMS} terms")
        escaped = term.replace('"', '""')
        literals.append(f'"{escaped}"')
    return " OR ".join(literals)


def search_knowledge(
    db: Session, query: str, *, top_k: int | None = None
) -> list[KnowledgeMatch]:
    limit = settings.KNOWLEDGE_TOP_K if top_k is None else top_k
    if type(limit) is not int or not 1 <= limit <= MAX_KNOWLEDGE_TOP_K:
        raise ValidationError(f"Search result limit must be an integer from 1 to {MAX_KNOWLEDGE_TOP_K}")
    match_query = _match_query(query)
    if not match_query:
        return []

    try:
        with db.begin():
            return repository.search_chunks(db, match_query=match_query, top_k=limit)
    except SQLAlchemyError:
        # The database exception can contain the bound search terms.
        pass
    raise ServiceError("Knowledge search failed")
