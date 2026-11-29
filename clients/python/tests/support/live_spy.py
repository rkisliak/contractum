"""A spy around a DB-API connection: every statement a live source sends, with its parameters.

``SpyConnection(conn)`` wraps a real driver connection or a fake; its cursors are ``SpyCursor``
objects that record ``(text, params)`` for each ``execute`` call and then hand the call to the
wrapped cursor. Everything else (fetches, attributes such as ``read_only``, context management)
goes straight to the wrapped object. Pass the spy to an adapter through its connection factory,
for example ``PostgresSource(spec, connect=lambda **kw: SpyConnection(psycopg.connect(**kw)))``.

A query object with ``as_string`` (psycopg ``sql.Composed``) is recorded as the text it renders
to on the wrapped connection, so the record is the exact text the database receives.
"""

from __future__ import annotations

from types import TracebackType
from typing import Any, Self


class SpyCursor:
    """A cursor that records each statement before passing it to the wrapped cursor."""

    def __init__(self, cursor: Any, spy: SpyConnection) -> None:
        self._cursor = cursor
        self._spy = spy

    def execute(self, query: Any, params: Any = None) -> Any:
        self._spy.record(query, params)
        if params is None:
            # Pass no argument: mssql-python would bind a None argument as a parameter.
            return self._cursor.execute(query)
        return self._cursor.execute(query, params)

    def executemany(self, query: Any, seq: Any) -> Any:
        for params in seq:
            self._spy.record(query, params)
        return self._cursor.executemany(query, seq)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._cursor, name)

    def __enter__(self) -> Self:
        self._cursor.__enter__()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._cursor.__exit__(exc_type, exc, traceback)


class SpyConnection:
    """A connection whose cursors record every statement in ``statements``."""

    _conn: Any
    statements: list[tuple[str, tuple[Any, ...]]]

    def __init__(self, conn: Any) -> None:
        object.__setattr__(self, "_conn", conn)
        object.__setattr__(self, "statements", [])

    @property
    def wrapped(self) -> Any:
        """The connection behind the spy (for tests that act on it directly)."""
        return self._conn

    def record(self, query: Any, params: Any) -> None:
        text = query.as_string(self._conn) if hasattr(query, "as_string") else str(query)
        params_tuple = tuple(params) if params is not None else ()
        self.statements.append((text, params_tuple))

    def cursor(self, *args: Any, **kwargs: Any) -> SpyCursor:
        return SpyCursor(self._conn.cursor(*args, **kwargs), self)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._conn, name, value)


def statements_of(spy: SpyConnection) -> list[str]:
    """The text of every statement ``spy`` recorded, in order."""
    return [text for text, _ in spy.statements]


__all__ = ["SpyConnection", "SpyCursor", "statements_of"]
