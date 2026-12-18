from datetime import datetime, timedelta

from sqlalchemy import select, text

from app.models.message import Message
from app.repositories import message as repository
from app.services import call, conversation, message


def test_expiry_applies_to_transcripts_and_inference_then_deletes_only_voice(
    db_session, monkeypatch,
):
    now = datetime(2026, 12, 18, 12)
    monkeypatch.setattr(repository, "utc_now", lambda: now)
    voice = conversation.create_conversation(db_session, channel="voice")
    chat = conversation.create_conversation(db_session, channel="chat")
    call.create_call(db_session, conversation_id=voice.id, direction="incoming")
    call.finish_call(db_session, voice.id, status="cancelled")
    cutoff = now - timedelta(days=30)
    with db_session.begin():
        db_session.add_all([
            Message(conversation_id=voice.id, role="user", content="expired speech", created_at=cutoff),
            Message(conversation_id=voice.id, role="assistant", content="recent reply", created_at=now),
            Message(conversation_id=chat.id, role="user", content="old chat", created_at=cutoff),
        ])

    assert [row.content for row in message.get_messages(db_session, voice.id)] == ["recent reply"]
    assert [row.content for row in message.get_messages(db_session, chat.id)] == ["old chat"]
    with db_session.begin():
        history = repository.get_context_history(db_session, voice.id, byte_limit=100)
        assert [row.content for row in history] == ["recent reply"]
        assert db_session.scalar(text("PRAGMA secure_delete")) == 1

    repository.purge_expired_voice_messages(db_session)
    repository.purge_expired_voice_messages(db_session)
    assert call.get_call(db_session, voice.id).status == "cancelled"
    with db_session.begin():
        contents = db_session.scalars(select(Message.content)).all()
        assert set(contents) == {"recent reply", "old chat"}
