import logging

from anyio import sleep, to_thread
from sqlalchemy.exc import SQLAlchemyError

from app.db.session import SessionLocal
from app.repositories.message import purge_expired_voice_messages


SWEEP_SECONDS = 15 * 60
logger = logging.getLogger(__name__)


def purge() -> None:
    with SessionLocal() as db:
        purge_expired_voice_messages(db)


async def sweep_transcripts() -> None:
    while True:
        await sleep(SWEEP_SECONDS)
        try:
            await to_thread.run_sync(purge)
        except SQLAlchemyError:
            logger.warning("Voice transcript retention sweep failed")
