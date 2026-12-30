import logging
import sys
from typing import Literal, TextIO

import structlog

_handler: logging.Handler | None = None


class _DropUvicornAppException(logging.Filter):
    """RequestIdMiddleware already logs unhandled exceptions with the request id."""

    def filter(self, record: logging.LogRecord) -> bool:
        duplicate = record.name == "uvicorn.error" and record.msg == "Exception in ASGI application"
        return not duplicate


def configure_logging(
    log_format: Literal["json", "console"], log_level: str, stream: TextIO | None = None
) -> None:
    """Render structlog and stdlib logging (uvicorn, alembic, libraries) through one handler.

    Logs go to `stream`, stdout by default; the admin CLI passes stderr to keep stdout for output.
    """
    global _handler
    level = logging.getLevelNamesMapping()[log_level.upper()]
    shared: list[structlog.typing.Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
    ]
    if log_format == "json":
        renderer: list[structlog.typing.Processor] = [
            # No frame locals: they would put invite codes and user text into the log.
            structlog.processors.ExceptionRenderer(
                structlog.tracebacks.ExceptionDictTransformer(show_locals=False)
            ),
            structlog.processors.JSONRenderer(),
        ]
    else:
        renderer = [structlog.dev.ConsoleRenderer()]

    structlog.configure(
        processors=[*shared, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        logger_factory=structlog.stdlib.LoggerFactory(),
    )
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=[*shared, structlog.stdlib.ExtraAdder()],
            processors=[structlog.stdlib.ProcessorFormatter.remove_processors_meta, *renderer],
        )
    )
    handler.addFilter(_DropUvicornAppException())
    root = logging.getLogger()
    # Replace only our own previous handler; leave others (e.g. pytest's) alone.
    if _handler is not None:
        root.removeHandler(_handler)
    root.addHandler(handler)
    root.setLevel(level)
    _handler = handler

    # uvicorn installs its own plain-text handlers before calling the app factory.
    # uvicorn.access is left as uvicorn set it: the image runs with --no-access-log.
    for name in ("uvicorn", "uvicorn.error"):
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.propagate = True
    # SQLAlchemy logs every statement when its effective level is INFO.
    logging.getLogger("sqlalchemy").setLevel(logging.WARNING)
    # The Anthropic SDK logs whole request bodies, users' text included, at DEBUG.
    logging.getLogger("anthropic").setLevel(logging.WARNING)
