"""Loguru setup that also captures stdlib logging (uvicorn, libraries)."""

import inspect
import logging
import re
import sys

from loguru import logger

# Sign-in answers come back in the query string (?code=...&state=...), and the Agent's install
# manifest is asked for with its one-time code (?code=kqi_...).
_SIGN_IN_QUERY = re.compile(r"(/api/v1/(?:auth|agent)/[^\s?\"]*)\?[^\s\"]*")


class InterceptHandler(logging.Handler):
    """Route stdlib log records to loguru."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            level: str | int = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno
        # Find the caller outside the logging module so loguru reports the real source.
        frame, depth = inspect.currentframe(), 0
        while frame and (depth == 0 or frame.f_code.co_filename == logging.__file__):
            frame = frame.f_back
            depth += 1
        logger.opt(depth=depth, exception=record.exc_info).log(
            level, _SIGN_IN_QUERY.sub(r"\1?...", record.getMessage())
        )


def setup_logging(level: str = "INFO", json: bool = False) -> None:
    logger.remove()
    logger.add(sys.stdout, level=level.upper(), serialize=json, backtrace=False, diagnose=False)

    logging.basicConfig(handlers=[InterceptHandler()], level=0, force=True)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "fastapi"):
        std_logger = logging.getLogger(name)
        std_logger.handlers = [InterceptHandler()]
        std_logger.propagate = False
    # LiteLLM has its own handler and would print every prompt and answer, with parts of the key.
    for name in ("LiteLLM", "LiteLLM Router", "LiteLLM Proxy"):
        logging.getLogger(name).setLevel(logging.WARNING)
