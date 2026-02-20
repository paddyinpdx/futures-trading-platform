"""
Centralized logging for Keryx
"""

import logging
import os
import sys
from datetime import datetime


class KeryxFormatter(logging.Formatter):
    """Custom formatter with consistent timestamp and icon support."""

    LEVEL_ICONS = {
        "DEBUG": "🐛",
        "INFO": "ℹ️",
        "WARNING": "⚠️",
        "ERROR": "❌",
    }

    def format(self, record: logging.LogRecord) -> str:
        icon = getattr(record, "icon", self.LEVEL_ICONS.get(record.levelname, "ℹ️"))
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        level = record.levelname
        return f"{icon} [{timestamp}] [{level}] {record.getMessage()}"


def _setup_logger() -> logging.Logger:
    """Configure centralized logging."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(KeryxFormatter())

    app_logger = logging.getLogger("keryx")
    app_logger.addHandler(handler)
    app_logger.propagate = False

    level = os.getenv("LOG_LEVEL", "INFO").upper()
    app_logger.setLevel(getattr(logging, level, logging.INFO))

    # Suppress noisy loggers
    logging.getLogger("uvicorn").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.error").setLevel(logging.WARNING)
    logging.getLogger("asyncpg").setLevel(logging.WARNING)
    logging.getLogger("watchfiles").setLevel(logging.WARNING)
    logging.getLogger("websockets").setLevel(logging.ERROR)
    logging.getLogger("ib_async").setLevel(logging.CRITICAL)

    return app_logger


_logger = _setup_logger()


def set_level(level: str) -> None:
    """Set log level at runtime. Options: DEBUG, INFO, WARNING, ERROR"""
    _logger.setLevel(getattr(logging, level.upper(), logging.INFO))


def log_info(message: str, icon: str = "ℹ️") -> None:
    """Log info message with icon."""
    _logger.info(message, extra={"icon": icon})


def log_debug(message: str, icon: str = "🐛") -> None:
    """Log debug message with icon."""
    _logger.debug(message, extra={"icon": icon})


def log_error(message: str, icon: str = "❌") -> None:
    """Log error message with icon."""
    _logger.error(message, extra={"icon": icon})


def log_warning(message: str, icon: str = "⚠️") -> None:
    """Log warning message with icon."""
    _logger.warning(message, extra={"icon": icon})
