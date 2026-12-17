from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from pydantic import ValidationError as SettingsValidationError
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings, settings
from app.db import session
from app.models.knowledge import KnowledgeChunk, KnowledgeDocument
from app.repositories import knowledge as repository
from app.services import knowledge, knowledge_retrieval
from app.services.exceptions import NotFoundError, ServiceError, ValidationError


@pytest.fixture
def knowledge_db(tmp_path, monkeypatch):
    path = (tmp_path / "knowledge.db").as_posix()
    engine = create_engine(f"sqlite:///{path}")
    event.listen(engine, "connect", session.enable_foreign_keys)
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "migrations"))
    try:
        with monkeypatch.context() as patch:
            patch.setattr(session, "engine", engine)
            command.upgrade(config, "head")
        with Session(engine, autoflush=False, expire_on_commit=False) as db:
            yield db
    finally:
        engine.dispose()


def test_chunk_text_defaults_and_short_document():
    assert list(knowledge.chunk_text("  Short example.\n")) == ["  Short example.\n"]
    assert list(knowledge.chunk_text("x" * 1_001)) == ["x" * 1_000, "x" * 151]
    assert list(knowledge.chunk_text("abc", chunk_size=1, overlap=0)) == ["a", "b", "c"]


@pytest.mark.parametrize(
    ("content", "first"),
    [
        ("Alpha beta gamma delta.", "Alpha beta "),
        ("একটি নমুনা।আরও কিছু নমুনা।", "একটি নমুনা।"),
    ],
)
def test_chunk_boundaries_preserve_original_text(content, first):
    chunks = list(knowledge.chunk_text(content, chunk_size=13, overlap=3))
    assert chunks[0] == first
    assert all(3 < len(chunk) <= 13 for chunk in chunks)
    assert all(left[-3:] == right[:3] for left, right in zip(chunks, chunks[1:]))
    assert chunks[0] + "".join(chunk[3:] for chunk in chunks[1:]) == content
    assert chunks == list(knowledge.chunk_text(content, chunk_size=13, overlap=3))


@pytest.mark.parametrize("unit", ["কি", "ক্ত", "👩‍💻", "👍🏽"])
def test_hard_split_prefers_complete_joined_sequences(unit):
    content = unit * 5
    chunks = list(knowledge.chunk_text(content, chunk_size=len(unit) + 1, overlap=0))
    assert chunks == [unit] * 5
    assert "".join(chunks) == content
    assert list(knowledge.chunk_text(unit, chunk_size=1, overlap=0)) == list(unit)


def test_hard_split_prefers_safe_overlap_boundaries():
    content = "কি" * 8
    chunks = list(knowledge.chunk_text(content, chunk_size=5, overlap=2))
    assert chunks == ["কিকি"] * 7
    assert chunks[0] + "".join(chunk[2:] for chunk in chunks[1:]) == content


def test_hard_split_protects_chunk_end_when_exact_overlap_prevents_two_safe_boundaries():
    content = "কি" * 8
    chunks = list(knowledge.chunk_text(content, chunk_size=5, overlap=1))
    assert chunks[0] == "কিকি"
    assert chunks[0] + "".join(chunk[1:] for chunk in chunks[1:]) == content


def test_chunk_count_limit_is_exact_and_checked_incrementally():
    assert sum(1 for _ in knowledge.chunk_text("x" * 2_000, chunk_size=1, overlap=0)) == 2_000
    chunks = knowledge.chunk_text("x" * 2_001, chunk_size=1, overlap=0)
    for _ in range(2_000):
        assert next(chunks) == "x"
    with pytest.raises(ValidationError, match="2,000 chunks"):
        next(chunks)


def test_chunk_count_limit_includes_shortened_boundary_aware_chunks():
    chunks = knowledge.chunk_text("a " * 2_002, chunk_size=5, overlap=2)
    assert next(chunks) == "a a "
    with pytest.raises(ValidationError, match="2,000 chunks"):
        sum(map(len, chunks))


def test_total_emitted_code_point_limit_is_exact():
    chunks = knowledge.chunk_text("x" * 1_501_000, chunk_size=2_000, overlap=1_000)
    assert sum(map(len, chunks)) == 3_000_000
    with pytest.raises(ValidationError, match="3,000,000 emitted code points"):
        sum(map(len, knowledge.chunk_text("x" * 1_501_001, chunk_size=2_000, overlap=1_000)))


@pytest.mark.parametrize(
    ("content", "size", "overlap"),
    [
        ("\u2003\n", 8, 1),
        ("text", 0, 0),
        ("text", True, 0),
        ("text", 8, -1),
        ("text", 8, 5),
        ("text", 8, 8),
        ("text", 8, 1.5),
    ],
)
def test_invalid_chunk_inputs(content, size, overlap):
    with pytest.raises(ValidationError):
        knowledge.chunk_text(content, chunk_size=size, overlap=overlap)


def test_knowledge_settings_validate_limits():
    with pytest.raises(SettingsValidationError, match="KNOWLEDGE_MAX_DOCUMENT_CHARS"):
        Settings(_env_file=None, KNOWLEDGE_MAX_DOCUMENT_CHARS=0)
    with pytest.raises(SettingsValidationError, match="KNOWLEDGE_CHUNK_OVERLAP"):
        Settings(_env_file=None, KNOWLEDGE_CHUNK_SIZE=500_000, KNOWLEDGE_CHUNK_OVERLAP=499_999)
    assert Settings(
        _env_file=None, KNOWLEDGE_CHUNK_SIZE=500_000, KNOWLEDGE_CHUNK_OVERLAP=250_000
    ).KNOWLEDGE_CHUNK_OVERLAP == 250_000


@pytest.mark.parametrize(
    ("title", "content"),
    [
        (" ", "Valid text"),
        ("x" * 201, "Valid text"),
        ("Example", " \n"),
        ("Example", "x" * 101),
        ("Example", "text\x00"),
        ("Example", "\ud800"),
    ],
)
def test_invalid_documents_are_rejected_before_transaction(db_session, monkeypatch, title, content):
    monkeypatch.setattr(settings, "KNOWLEDGE_MAX_DOCUMENT_CHARS", 100)
    with pytest.raises(ValidationError):
        knowledge.create_document(db_session, title=title, content=content)
    assert not db_session.in_transaction()


def test_document_id_validation_and_missing_documents(knowledge_db):
    for invalid_id in (0, -1, True, 2**63):
        with pytest.raises(ValidationError):
            knowledge.get_document(knowledge_db, invalid_id)
    with pytest.raises(NotFoundError):
        knowledge.get_document(knowledge_db, 999)
    with pytest.raises(NotFoundError):
        knowledge.update_document(knowledge_db, 999, title="Example", content="Synthetic text")
    with pytest.raises(NotFoundError):
        knowledge.delete_document(knowledge_db, 999)
    assert not knowledge_db.in_transaction()


def _matches(db, term):
    return db.scalars(text("""
        SELECT rowid FROM knowledge_chunks_fts WHERE knowledge_chunks_fts MATCH :term
    """), {"term": term}).all()


def test_document_lifecycle_replaces_chunks_and_fts_entries(knowledge_db, monkeypatch):
    db = knowledge_db
    monkeypatch.setattr(settings, "KNOWLEDGE_CHUNK_SIZE", 40)
    monkeypatch.setattr(settings, "KNOWLEDGE_CHUNK_OVERLAP", 5)
    content = "Papaya " + ("a sample sentence. " * 100)
    monkeypatch.setattr(settings, "KNOWLEDGE_MAX_DOCUMENT_CHARS", len(content))
    document = knowledge.create_document(db, title="  Example  ", content=content)
    document_id = document.id
    assert knowledge.get_document(db, document_id).title == "Example"
    with db.begin():
        chunks = repository.get_chunks(db, document_id)
        assert len(chunks) > 1
        assert [chunk.chunk_index for chunk in chunks] == list(range(len(chunks)))
        assert chunks[0].content + "".join(chunk.content[5:] for chunk in chunks[1:]) == content
        assert _matches(db, "papaya") == [chunks[0].id]

    replacement = "আম একটি মিষ্টি ফল।"
    document = knowledge.update_document(db, document_id, title="Updated", content=replacement)
    assert (document.title, document.content) == ("Updated", replacement)
    with db.begin():
        chunks = repository.get_chunks(db, document_id)
        assert [(chunk.chunk_index, chunk.content) for chunk in chunks] == [(0, replacement)]
        assert _matches(db, "papaya") == []
        assert _matches(db, "আম") == [chunks[0].id]

    knowledge.delete_document(db, document_id)
    with pytest.raises(NotFoundError):
        knowledge.get_document(db, document_id)
    with db.begin():
        assert repository.get_chunks(db, document_id) == []
        assert _matches(db, "আম") == []


@pytest.mark.parametrize(
    ("size", "overlap", "content", "error"),
    [
        (1, 0, "x" * 2_001, "2,000 chunks"),
        (4, 2, "abcdefgh", "10 emitted code points"),
    ],
)
def test_chunk_limits_reject_create_and_update_before_any_sql(
    knowledge_db, monkeypatch, size, overlap, content, error
):
    db = knowledge_db
    original = knowledge.create_document(db, title="Original", content="Papaya")
    monkeypatch.setattr(settings, "KNOWLEDGE_CHUNK_SIZE", size)
    monkeypatch.setattr(settings, "KNOWLEDGE_CHUNK_OVERLAP", overlap)
    if overlap:
        monkeypatch.setattr(knowledge, "MAX_EMITTED_CODE_POINTS", 10)

    def unexpected_sql(*args):
        pytest.fail("Chunk limit validation must finish before database writes")

    event.listen(db.bind, "before_cursor_execute", unexpected_sql)
    try:
        with pytest.raises(ValidationError, match=error):
            knowledge.create_document(db, title="New", content=content)
        with pytest.raises(ValidationError, match=error):
            knowledge.update_document(db, original.id, title="New", content=content)
        assert not db.in_transaction()
    finally:
        event.remove(db.bind, "before_cursor_execute", unexpected_sql)

    with db.begin():
        assert db.scalars(select(KnowledgeDocument.title)).all() == ["Original"]
        assert [chunk.content for chunk in repository.get_chunks(db, original.id)] == ["Papaya"]
        assert _matches(db, "papaya")


def test_delete_is_one_statement_across_two_sessions(knowledge_db):
    db = knowledge_db
    document = knowledge.create_document(db, title="Original", content="Papaya")
    document_id = document.id
    statements = []
    with Session(db.bind) as observer:
        def observe_before_commit(execution):
            statements.append(execution.is_delete)
            assert execution.is_delete, "Deletion must not read before acquiring a write lock"
            result = execution.invoke_statement()
            with observer.begin():
                assert observer.get(KnowledgeDocument, document_id).title == "Original"
                assert _matches(observer, "papaya")
            return result

        event.listen(db, "do_orm_execute", observe_before_commit, retval=True)
        try:
            knowledge.delete_document(db, document_id)
        finally:
            event.remove(db, "do_orm_execute", observe_before_commit)
        assert statements == [True]
        with observer.begin():
            assert observer.get(KnowledgeDocument, document_id) is None
            assert repository.get_chunks(observer, document_id) == []
            assert _matches(observer, "papaya") == []


def test_delete_does_not_remove_reused_id_after_stale_lookup(knowledge_db, monkeypatch):
    deleting_session = knowledge_db
    original = knowledge.create_document(deleting_session, title="Original", content="Papaya")
    document_id = original.id
    get_document = repository.get_document
    reused_during_lookup = False

    with Session(deleting_session.bind, expire_on_commit=False) as competing_session:
        def reuse_document_id(*, original_still_present):
            with competing_session.begin():
                deleted = repository.delete_document_by_id(competing_session, document_id)
                assert deleted is original_still_present
            replacement = knowledge.create_document(
                competing_session, title="Replacement", content="Mango"
            )
            assert replacement.id == document_id

        def interleave_after_lookup(db, requested_id, *, refresh=False):
            nonlocal reused_during_lookup
            document = get_document(db, requested_id, refresh=refresh)
            if db is deleting_session and requested_id == document_id:
                assert document is not None and document.title == "Original"
                # The old implementation had already selected its target, but had
                # yet to issue the DELETE. Reuse the ID before that stale delete.
                reuse_document_id(original_still_present=True)
                reused_during_lookup = True
            return document

        monkeypatch.setattr(repository, "get_document", interleave_after_lookup)
        knowledge.delete_document(deleting_session, document_id)
        if not reused_during_lookup:
            # The atomic DELETE selected and removed the original in one statement.
            # A replacement inserted earlier would legitimately be its target by ID.
            reuse_document_id(original_still_present=False)

        with competing_session.begin():
            replacement = get_document(competing_session, document_id, refresh=True)
            assert replacement is not None, "A stale delete removed the replacement row"
            assert (replacement.title, replacement.content) == ("Replacement", "Mango")
            assert _matches(competing_session, "papaya") == []
            assert _matches(competing_session, "mango")


def test_replacement_refreshes_stale_document_identity(knowledge_db):
    db = knowledge_db
    original = knowledge.create_document(db, title="Original", content="Papaya")
    document_id = original.id
    with Session(db.bind) as other:
        knowledge.delete_document(other, document_id)
        replacement = knowledge.create_document(other, title="Other", content="Mango")
        assert replacement.id == document_id

    assert (original.title, original.content) == ("Original", "Papaya")
    knowledge.update_document(db, document_id, title="Original", content="Papaya")
    with Session(db.bind) as observer:
        document = observer.get(KnowledgeDocument, document_id)
        assert (document.title, document.content) == ("Original", "Papaya")
        chunks = repository.get_chunks(observer, document_id)
        assert [chunk.content for chunk in chunks] == ["Papaya"]
        assert _matches(observer, "papaya") == [chunks[0].id]
        assert _matches(observer, "mango") == []


@pytest.mark.parametrize("replace", [False, True])
def test_ingestion_rolls_back_document_chunks_and_fts(knowledge_db, monkeypatch, replace):
    db = knowledge_db
    monkeypatch.setattr(settings, "KNOWLEDGE_CHUNK_SIZE", 16)
    monkeypatch.setattr(settings, "KNOWLEDGE_CHUNK_OVERLAP", 2)
    original = None
    if replace:
        original = knowledge.create_document(db, title="Original", content="Papaya")
    with db.begin():
        db.execute(text("""
            CREATE TRIGGER fail_chunk_ingestion BEFORE INSERT ON knowledge_chunks
            WHEN new.chunk_index = 1
            BEGIN
                SELECT RAISE(ABORT, 'synthetic chunk insertion failure');
            END
        """))

    with pytest.raises(IntegrityError, match="synthetic chunk insertion failure"):
        if original is None:
            knowledge.create_document(db, title="New", content="Mango " * 10)
        else:
            knowledge.update_document(db, original.id, title="New", content="Mango " * 10)

    with db.begin():
        assert _matches(db, "mango") == []
        documents = db.scalars(select(KnowledgeDocument)).all()
        chunks = db.scalars(select(KnowledgeChunk)).all()
        if replace:
            assert [(doc.title, doc.content) for doc in documents] == [("Original", "Papaya")]
            assert [chunk.content for chunk in chunks] == ["Papaya"]
            assert _matches(db, "papaya") == [chunks[0].id]
        else:
            assert documents == []
            assert chunks == []


def test_delete_failure_restores_document_chunks_and_fts(knowledge_db):
    db = knowledge_db
    document = knowledge.create_document(db, title="Example", content="Papaya")
    document_id = document.id
    with db.begin():
        db.execute(text("""
            CREATE TRIGGER fail_document_deletion AFTER DELETE ON knowledge_documents
            BEGIN
                SELECT RAISE(ABORT, 'synthetic document deletion failure');
            END
        """))

    with pytest.raises(IntegrityError, match="synthetic document deletion failure"):
        knowledge.delete_document(db, document_id)

    assert knowledge.get_document(db, document_id).content == "Papaya"
    with db.begin():
        chunks = repository.get_chunks(db, document_id)
        assert [chunk.content for chunk in chunks] == ["Papaya"]
        assert _matches(db, "papaya") == [chunks[0].id]


def test_search_ranks_by_bm25_then_chunk_id(knowledge_db):
    db = knowledge_db
    first = knowledge.create_document(db, title="First", content="Papaya pear pear")
    second = knowledge.create_document(db, title="Second", content="Papaya pear pear")
    strongest = knowledge.create_document(db, title="Strongest", content="Papaya papaya papaya")
    knowledge.create_document(db, title="Papaya title only", content="Unrelated")

    results = knowledge_retrieval.search_knowledge(db, "PAPAYA")
    assert [result.document_id for result in results] == [strongest.id, first.id, second.id]
    assert results[0].score < results[1].score == results[2].score
    assert results[1].chunk_id < results[2].chunk_id
    with db.begin():
        assert results[0].chunk_id == repository.get_chunks(db, strongest.id)[0].id
    assert (results[0].title, results[0].content) == ("Strongest", "Papaya papaya papaya")
    assert knowledge_retrieval.search_knowledge(db, "papaya") == results


def test_search_english_bangla_and_unicode_punctuation(knowledge_db):
    db = knowledge_db
    english = knowledge.create_document(db, title="English", content="Papaya is delicious.")
    bangla = knowledge.create_document(db, title="বাংলা", content="আম একটি মিষ্টি ফল।")
    knowledge.create_document(db, title="Other", content="Orange juice.")

    results = knowledge_retrieval.search_knowledge(db, "“PAPAYA”—‘মিষ্টি’॥")
    assert {result.document_id for result in results} == {english.id, bangla.id}
    result, = knowledge_retrieval.search_knowledge(db, "মিষ্টি।")
    assert (result.document_id, result.title, result.content) == (bangla.id, "বাংলা", "আম একটি মিষ্টি ফল।")


def test_search_does_not_interpret_fts_operators_or_prefixes(knowledge_db):
    db = knowledge_db
    exact = knowledge.create_document(db, title="Exact", content="Papaya")
    knowledge.create_document(db, title="Prefix", content="Papayas")
    knowledge.create_document(db, title="Unrelated", content="Guava")

    results = knowledge_retrieval.search_knowledge(db, 'content:NEAR("papaya"* AND absent) NOT missing')
    assert [result.document_id for result in results] == [exact.id]


def test_search_binds_sql_like_input_as_match_data(knowledge_db):
    db = knowledge_db
    document = knowledge.create_document(db, title="Example", content="Papaya")
    queries = []

    def capture(_conn, _cursor, statement, parameters, _context, _executemany):
        queries.append((statement, parameters))

    event.listen(db.bind, "before_cursor_execute", capture)
    try:
        assert knowledge_retrieval.search_knowledge(db, "absent' OR '1'='1' --") == []
    finally:
        event.remove(db.bind, "before_cursor_execute", capture)
    (statement, parameters), = queries
    assert "MATCH ?" in statement and "LIMIT ?" in statement
    assert "absent" not in statement
    assert parameters == ('"absent" OR "OR" OR "1" OR "1"', 3)
    assert knowledge.get_document(db, document.id).title == "Example"


def test_search_uses_configured_top_k_and_allows_maximum(knowledge_db, monkeypatch):
    db = knowledge_db
    for index in range(11):
        knowledge.create_document(db, title=f"Example {index}", content="Papaya")
    assert len(knowledge_retrieval.search_knowledge(db, "Papaya")) == 3
    monkeypatch.setattr(settings, "KNOWLEDGE_TOP_K", 5)
    assert len(knowledge_retrieval.search_knowledge(db, "Papaya")) == 5
    assert len(knowledge_retrieval.search_knowledge(db, "Papaya", top_k=10)) == 10
    with pytest.raises(SettingsValidationError, match="KNOWLEDGE_TOP_K"):
        Settings(_env_file=None, KNOWLEDGE_TOP_K=11)


@pytest.mark.parametrize("limit", [0, 11, True, 1.5])
def test_search_rejects_invalid_top_k(db_session, limit):
    with pytest.raises(ValidationError, match="Search result limit"):
        knowledge_retrieval.search_knowledge(db_session, "Papaya", top_k=limit)
    assert not db_session.in_transaction()


@pytest.mark.parametrize("query", ["", " \u2003\n", "।—?!“”", "\u09bf\u09cd"])
def test_search_without_terms_does_not_access_database(db_session, query):
    assert knowledge_retrieval.search_knowledge(db_session, query) == []
    assert not db_session.in_transaction()


def test_search_query_limits_in_code_points_and_terms(knowledge_db):
    db = knowledge_db
    assert knowledge_retrieval.search_knowledge(db, "ক" * 1_000) == []
    with pytest.raises(ValidationError, match="1,000 code points"):
        knowledge_retrieval.search_knowledge(db, "ক" * 1_001)
    assert knowledge_retrieval.search_knowledge(db, " ".join(["absent"] * 32)) == []
    with pytest.raises(ValidationError, match="32 terms"):
        knowledge_retrieval.search_knowledge(db, " ".join(["absent"] * 33))
    assert not db.in_transaction()


def test_search_reflects_document_update_and_delete(knowledge_db):
    db = knowledge_db
    document = knowledge.create_document(db, title="Before", content="Papaya")
    assert knowledge_retrieval.search_knowledge(db, "papaya")[0].title == "Before"
    knowledge.update_document(db, document.id, title="After", content="Mango")
    assert knowledge_retrieval.search_knowledge(db, "papaya") == []
    result, = knowledge_retrieval.search_knowledge(db, "mango")
    assert (result.document_id, result.title, result.content) == (document.id, "After", "Mango")
    knowledge.delete_document(db, document.id)
    assert knowledge_retrieval.search_knowledge(db, "mango") == []


def test_search_sanitizes_database_failure(db_session, monkeypatch, caplog):
    def fail(_db, *, match_query, top_k):
        raise SQLAlchemyError(f"Synthetic failure containing {match_query}")

    monkeypatch.setattr(repository, "search_chunks", fail)
    with pytest.raises(ServiceError, match="^Knowledge search failed$") as result:
        knowledge_retrieval.search_knowledge(db_session, "sensitiveexample")
    assert result.value.__context__ is None
    assert "sensitiveexample" not in caplog.text
    assert not db_session.in_transaction()
