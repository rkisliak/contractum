"""Keep source secrets out of every message, log record and traceback.

Each live connection owns one ``Redactor``. Its secrets are registered the moment they are
loaded (``credentials.resolve_secrets``), and its ``clean`` replaces each of them, in plain and
URL-quoted form, with ``***``. Two patterns catch secrets it was never told about: the password
of ``user:password@`` and the value of ``password=...``-style keys.

There is no shared list of secrets: a redactor is tracked only in a weak set, so the debug
traceback of the CLI can pass through every live redactor (``clean_all``), and two sources used
in parallel threads never remove each other's secrets. ``quiet_driver_loggers`` raises the
database driver loggers to CRITICAL while a driver call runs and installs a log record factory
that masks every record when it is created, so the child loggers of the drivers, children with
their own level and loggers created during the call are covered before any handler sees them.
"""

from __future__ import annotations

import logging
import re
import threading
import traceback
import urllib.parse
import weakref
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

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

# The characters that end a run of text which may hold user:password before an "@". Splitting on
# them and looking at each run once keeps the search linear.
_RUN_END = re.compile(r"([\s@/'\"])")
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
        return _clean_patterns(self.mask_registered(text))

    def mask_registered(self, text: str) -> str:
        """``text`` with only the registered secrets masked (no pattern matching)."""
        with self._lock:
            values = sorted(self._values, key=len, reverse=True)
        for value in values:
            text = text.replace(value, MASK)
        return text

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


def _mask_userinfo(text: str) -> str:
    """Mask the password: everything after the first ":" that follows a user name, before "@"."""
    # re.split keeps the separators: runs are at even positions, each followed by its separator.
    pieces = _RUN_END.split(text)
    for index in range(0, len(pieces) - 1, 2):
        if pieces[index + 1] != "@":
            continue
        part = pieces[index]
        named = part.lstrip(":")
        user, _, secret = named.partition(":")
        if user and secret:
            pieces[index] = f"{part[: len(part) - len(named)]}{user}:{MASK}@"
            pieces[index + 1] = ""
    return "".join(pieces)


def _clean_patterns(text: str) -> str:
    text = _mask_userinfo(text)
    return _SECRET_KEY.sub(lambda match: f"{match['key']}{match['sep']}{MASK}", text)


def _describe(exc: BaseException) -> str:
    message = str(exc) or repr(exc)
    return f"{type(exc).__name__}: {message}"


def _in_driver_namespace(name: str) -> bool:
    return any(name == root or name.startswith(root + ".") for root in DRIVER_LOGGERS)


def _redact_record(record: logging.LogRecord, redactors: tuple[Redactor, ...]) -> None:
    """Mask a record's message, arguments and traceback through every active redactor.

    A record of a driver logger (or any of its children) is always rewritten to its cleaned,
    formatted text. Any other record is rewritten only when it holds a registered secret, so
    the records of the caller keep their arguments and traceback otherwise.
    """
    try:
        text = record.getMessage()
    except (TypeError, ValueError):
        text = str(record.msg)
    if record.exc_info:
        text += "\n" + "".join(traceback.format_exception(*record.exc_info))
    masked = text
    for redactor in redactors:
        masked = redactor.mask_registered(masked)
    if masked == text and not _in_driver_namespace(record.name):
        return
    record.msg = _clean_patterns(masked)
    record.args = None
    record.exc_info = None
    record.exc_text = None
    record.stack_info = None


_quiet_lock = threading.Lock()
_saved_levels: dict[str, int] = {}
_active: tuple[Redactor, ...] = ()
_previous_factory: Callable[..., logging.LogRecord] | None = None
_factory_in_chain = False


def _redacting_factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
    """The record factory installed while a driver call runs: every record is masked at birth.

    Masking where the record is created (not in a logger filter) covers the child loggers of
    the drivers, children with their own level and loggers created during the call, before
    any handler sees the record.
    """
    previous = _previous_factory or logging.LogRecord
    record = previous(*args, **kwargs)
    redactors = _active
    if redactors:
        _redact_record(record, redactors)
    return record


@contextmanager
def quiet_driver_loggers(redactor: Redactor) -> Iterator[None]:
    """Raise ``DRIVER_LOGGERS`` to CRITICAL and mask every log record, for the block.

    While any block runs in any thread, each new log record passes through every active
    redactor. The levels and the previous record factory are restored when the last block
    ends; each block removes only its own redactor.
    """
    global _active, _previous_factory, _factory_in_chain
    loggers = [logging.getLogger(name) for name in DRIVER_LOGGERS]
    with _quiet_lock:
        if not _active:
            _saved_levels.clear()
            _saved_levels.update({logger.name: logger.level for logger in loggers})
            for logger in loggers:
                logger.setLevel(logging.CRITICAL)
            if not _factory_in_chain:
                _previous_factory = logging.getLogRecordFactory()
                logging.setLogRecordFactory(_redacting_factory)
                _factory_in_chain = True
        _active = (*_active, redactor)
    try:
        yield
    finally:
        with _quiet_lock:
            remaining = list(_active)
            remaining.remove(redactor)
            _active = tuple(remaining)
            if not _active:
                for logger in loggers:
                    logger.setLevel(_saved_levels.get(logger.name, logging.NOTSET))
                _saved_levels.clear()
                # A factory installed by someone else during the block wraps ours, so ours
                # stays in its chain as a pass-through and is reused by the next block.
                if logging.getLogRecordFactory() is _redacting_factory:
                    logging.setLogRecordFactory(_previous_factory or logging.LogRecord)
                    _previous_factory = None
                    _factory_in_chain = False


__all__ = [
    "DRIVER_LOGGERS",
    "MASK",
    "Redactor",
    "active_redactors",
    "clean_all",
    "quiet_driver_loggers",
]
