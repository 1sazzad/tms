import logging
import traceback


def _sanitize_uvicorn_error(record: logging.LogRecord) -> bool:
    # ASGI trace records include raw headers. WebSocket handshake logs include queries.
    if record.levelno < logging.DEBUG:
        return False
    if isinstance(record.msg, str) and '"WebSocket %s"' in record.msg:
        client, target, *rest = record.args
        record.args = (client, target.partition("?")[0], *rest)
    if record.exc_info:
        error_type, _, stack = record.exc_info
        locations = " -> ".join(
            f"{frame.f_code.co_name}:{lineno}" for frame, lineno in traceback.walk_tb(stack)
        )
        record.msg = "Uvicorn exception: %s at %s"
        record.args = (error_type.__name__ if error_type else "Unknown", locations or "unknown")
        record.exc_info = None
        record.exc_text = None
        record.stack_info = None
    return True


def _sanitize_uvicorn_access(record: logging.LogRecord) -> bool:
    # Uvicorn's access formatter expects these five positional arguments.
    if isinstance(record.args, tuple) and len(record.args) == 5:
        client, method, target, version, status = record.args
        record.args = (client, method, target.partition("?")[0], version, status)
    return True


def install_uvicorn_log_filters() -> None:
    logging.getLogger("uvicorn.asgi").addFilter(_sanitize_uvicorn_error)
    logging.getLogger("uvicorn.error").addFilter(_sanitize_uvicorn_error)
    logging.getLogger("uvicorn.access").addFilter(_sanitize_uvicorn_access)
