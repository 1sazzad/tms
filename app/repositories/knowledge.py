from dataclasses import dataclass

from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.models.knowledge import KnowledgeChunk, KnowledgeDocument


def create_document(db: Session, *, title: str, content: str) -> KnowledgeDocument:
    document = KnowledgeDocument(title=title, content=content)
    db.add(document)
    db.flush()
    return document


def get_document(
    db: Session, document_id: int, *, refresh: bool = False
) -> KnowledgeDocument | None:
    return db.get(KnowledgeDocument, document_id, populate_existing=refresh)


def update_document(
    db: Session, document: KnowledgeDocument, *, title: str, content: str
) -> KnowledgeDocument:
    document.title = title
    document.content = content
    # The version trigger must run even when a replacement has identical text.
    flag_modified(document, "content")
    db.flush()
    db.refresh(document, ["version_id"])
    return document


def delete_document(db: Session, document: KnowledgeDocument) -> None:
    db.delete(document)
    db.flush()


def delete_document_by_id(db: Session, document_id: int) -> bool:
    result = db.execute(
        delete(KnowledgeDocument)
        .where(KnowledgeDocument.id == document_id)
        .execution_options(synchronize_session="evaluate")
    )
    return result.rowcount == 1


def create_chunk(
    db: Session, *, document_id: int, chunk_index: int, content: str
) -> KnowledgeChunk:
    chunk = KnowledgeChunk(
        document_id=document_id, chunk_index=chunk_index, content=content
    )
    db.add(chunk)
    db.flush()
    return chunk


def get_chunks(db: Session, document_id: int) -> list[KnowledgeChunk]:
    statement = (
        select(KnowledgeChunk)
        .where(KnowledgeChunk.document_id == document_id)
        .order_by(KnowledgeChunk.chunk_index)
    )
    return list(db.scalars(statement))


def update_chunk(db: Session, chunk: KnowledgeChunk, *, content: str) -> KnowledgeChunk:
    chunk.content = content
    db.flush()
    return chunk


def delete_chunk(db: Session, chunk: KnowledgeChunk) -> None:
    db.delete(chunk)
    db.flush()


def delete_chunks(db: Session, document_id: int) -> None:
    db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.document_id == document_id))


@dataclass(frozen=True, slots=True)
class KnowledgeMatch:
    document_id: int
    title: str
    chunk_id: int
    content: str
    score: float


def search_chunks(db: Session, *, match_query: str, top_k: int) -> list[KnowledgeMatch]:
    rows = db.execute(
        text("""
            SELECT d.id, d.title, c.id, c.content, bm25(knowledge_chunks_fts) AS score
            FROM knowledge_chunks_fts
            JOIN knowledge_chunks AS c ON c.id = knowledge_chunks_fts.rowid
            JOIN knowledge_documents AS d ON d.id = c.document_id
            WHERE knowledge_chunks_fts MATCH :match_query
            ORDER BY score ASC, c.id ASC
            LIMIT :top_k
        """),
        {"match_query": match_query, "top_k": top_k},
    )
    return [KnowledgeMatch(*row) for row in rows]
