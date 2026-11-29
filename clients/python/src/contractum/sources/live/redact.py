"""Keep source secrets out of every message, log record and traceback.

Each live connection owns one ``Redactor``. Its secrets are registered the moment they are
loaded (``credentials.resolve_secrets``), and its ``clean`` replaces each of them, in plain and
URL-quoted form, with ``***``. Two patterns catch secrets it was never told about: the password
of ``user:password@`` and the value of ``password=...``-style keys.

There is no shared list of secrets: a redactor is tracked only in a weak set, so the debug
traceback of the CLI can pass through every live redactor (``clean_all``), and two sources used
in parallel threads never remove each other's secrets. ``quiet_driver_loggers`` raises the
database driver loggers to CRITICAL with a redacting filter while a driver call runs.
"""

from __future__ import annotations

import logging
import re
import threading
import traceback
import urllib.parse
import weakref
from collections.abc import Iterator
from contextlib import contextmanager

MASK = "***"
MAX_MESSAGE_CHARS = 1000
_MAX_CHAIN = 5

DRIVER_LOGGERS: tuple[str, ...] = (
    "psycopg",
    "mssql_python",
    "snowflake.connector",
    "databricks.sql",
    "databricks.sdk",
    "urllib3",
    "azure",
    "sqlglot",
)
"""The loggers of the database drivers and the libraries they use."""

# The password of user:password@ in a URL or connection string.
_USERINFO = re.compile(r"(?P<user>[^\s:/@'\"]+):(?P<secret>[^\s@/'\"]+)@")
# The value of a secret-looking key: password=..., "token": "...", PWD={...}. A braced ODBC value
# writes each } inside it as }}, so a doubled brace does not end the value.
_SECRET_KEY = re.compile(
    r"(?P<key>[\w.-]*(?:password|passwd|pwd|secret|token|passphrase)[\w.-]*)"
    r"(?P<sep>['\"]?\s*[=:]\s*)"
    r"(?P<value>'[^']*'|\"[^\"]*\"|\{(?:[^}]|\}\})*\}|[^\s;&,'\"]+)",
    re.IGNORECASE,
)

_live: weakref.WeakSet[Redactor] = weakref.WeakSet()
_live_lock = threading.Lock()


class Redactor:
    """Replaces the secrets of one connection with ``***`` in any text."""

    def __init__(self) -> None:
        self._values: set[str] = set()
        self._lock = threading.Lock()
        with _live_lock:
            _live.add(self)

    def __repr__(self) -> str:
        return f"Redactor({len(self._values)} secrets)"

    def register(self, value: str | None) -> None:
        """Redact ``value`` (and its URL-quoted forms) from now on; empty values are ignored."""
        if value is None or not value.strip():
            return
        forms = {value, urllib.parse.quote(value, safe=""), urllib.parse.quote_plus(value)}
        with self._lock:
            self._values.update(forms)

    def clean(self, text: str) -> str:
        """``text`` with every registered secret and every secret-looking pattern masked."""
        with self._lock:
            values = sorted(self._values, key=len, reverse=True)
        for value in values:
            text = text.replace(value, MASK)
        return _clean_patterns(text)

    def clean_exception(self, exc: BaseException) -> str:
        """A one-line, redacted description of ``exc`` and the exceptions behind it.

        It covers the message (or the ``repr`` when the message is empty), ``__cause__`` and
        ``__context__``, at most five deep, and is cut to 1000 characters.
        """
        parts: list[str] = []
        seen: set[int] = set()
        current: BaseException | None = exc
        while current is not None and id(current) not in seen and len(parts) < _MAX_CHAIN:
            seen.add(id(current))
            parts.append(_describe(current))
            current = current.__cause__ or current.__context__
        text = " ".join(self.clean(" <- ".join(parts)).split())
        if len(text) > MAX_MESSAGE_CHARS:
            text = text[: MAX_MESSAGE_CHARS - 3] + "..."
        return text


def active_redactors() -> list[Redactor]:
    """Every redactor still in use (the debug traceback passes through all of them)."""
    with _live_lock:
        return list(_live)


def clean_all(text: str) -> str:
    """``text`` cleaned by every live redactor, then by the patterns."""
    for redactor in active_redactors():
        text = redactor.clean(text)
    return _clean_patterns(text)


def _clean_patterns(text: str) -> str:
    text = _USERINFO.sub(lambda match: f"{match['user']}:{MASK}@", text)
    return _SECRET_KEY.sub(lambda match: f"{match['key']}{match['sep']}{MASK}", text)


def _describe(exc: BaseException) -> str:
    message = str(exc) or repr(exc)
    return f"{type(exc).__name__}: {message}"


class _RedactingFilter(logging.Filter):
    """Masks a record's message (with its arguments and traceback) through one redactor."""

    def __init__(self, redactor: Redactor) -> None:
        super().__init__()
        self._redactor = redactor

    def filter(self, record: logging.LogRecord) -> bool:
        text = record.getMessage()
        if record.exc_info:
            text += "\n" + "".join(traceback.format_exception(*record.exc_info))
        elif record.exc_text:
            text += "\n" + record.exc_text
        record.msg = self._redactor.clean(text)
        record.args = None
        record.exc_info = None
        record.exc_text = None
        record.stack_info = None
        return True


_quiet_lock = threading.Lock()
_quiet_depth = 0
_saved_levels: dict[str, int] = {}


@contextmanager
def quiet_driver_loggers(redactor: Redactor) -> Iterator[None]:
    """Raise ``DRIVER_LOGGERS`` to CRITICAL and mask what still gets through, for the block.

    The levels are restored when the last block running in any thread ends; each block removes
    only its own filter.
    """
    global _quiet_depth
    loggers = [logging.getLogger(name) for name in DRIVER_LOGGERS]
    filter_ = _RedactingFilter(redactor)
    with _quiet_lock:
        if _quiet_depth == 0:
            _saved_levels.clear()
            _saved_levels.update({logger.name: logger.level for logger in loggers})
            for logger in loggers:
                logger.setLevel(logging.CRITICAL)
        _quiet_depth += 1
        for logger in loggers:
            logger.addFilter(filter_)
    try:
        yield
    finally:
        with _quiet_lock:
            for logger in loggers:
                logger.removeFilter(filter_)
            _quiet_depth -= 1
            if _quiet_depth == 0:
                for logger in loggers:
                    logger.setLevel(_saved_levels.get(logger.name, logging.NOTSET))
                _saved_levels.clear()


__all__ = [
    "DRIVER_LOGGERS",
    "MASK",
    "Redactor",
    "active_redactors",
    "clean_all",
    "quiet_driver_loggers",
]
