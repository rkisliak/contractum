"""What the pytest plugin and the ``assert_conforms`` helper stand on.

``ContractResolver`` turns a contract reference into a ``ContractVersion`` once per pytest session
(fewer audited reads on the server). ``SourceConnections`` opens one connection per live source
for the session and closes them all at its end. ``assert_conforms`` tests data against a contract
and raises ``AssertionError`` with the engine-rendered, masked and bounded report text.

Nothing heavy is imported at module level: pyarrow, httpx and the client load only when a
fixture or ``assert_conforms`` is actually used, so an unrelated pytest run pays nothing. This
module does not import pytest either, so ``contractum.assert_conforms`` works without it.
"""

from __future__ import annotations

import os
import sys
import warnings
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from contractum.client import Client
    from contractum.contracts import ContractVersion
    from contractum.engine.masking import MaskMode
    from contractum.errors import ContractumError
    from contractum.report.model import Report
    from contractum.sources.live import LiveSource

DEFAULT_LOCK_NAME = "contractum.lock"
FROZEN_ENV = "CONTRACTUM_FROZEN"
_TRUE = frozenset({"1", "true", "yes", "on"})
_MAX_CHECKS = 20


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in _TRUE


def _under(base: Path, text: str) -> Path:
    path = Path(text)
    return path if path.is_absolute() else base / path


def lock_path_of(config: Any) -> Path:
    """The lock file named by ``--contractum-lock``, the ini value or the default.

    The command-line value is relative to the directory pytest was started in, the ini value to
    the rootdir.
    """
    given = config.getoption("contractum_lock")
    if given:
        return _under(Path(config.invocation_params.dir), str(given))
    return _under(Path(config.rootpath), str(config.getini("contractum_lock") or DEFAULT_LOCK_NAME))


class ContractResolver:
    """Resolve contract references for one pytest session, fetching each reference once."""

    def __init__(self, config: Any) -> None:
        self.frozen = bool(config.getoption("contractum_frozen")) or _env_flag(FROZEN_ENV)
        self.offline = bool(config.getoption("contractum_offline"))
        self.lock_path = lock_path_of(config)
        self._found: dict[str, ContractVersion] = {}
        self._client: Client | None = None

    @property
    def uses_lock(self) -> bool:
        """True when contracts come from the lock file instead of being resolved on the server."""
        return self.frozen or self.offline

    def client(self, fallback_url: str | None = None) -> Client:
        """The session's client, built on first use from ``CONTRACTUM_*`` and the profile file.

        ``fallback_url`` (the lock's server) fills in a URL nobody configured.
        """
        if self._client is None:
            from contractum.client import Client
            from contractum.errors import ConfigError

            try:
                self._client = Client.from_env()
            except ConfigError:
                if fallback_url is None:
                    raise
                self._client = Client.from_env(url=fallback_url)
        return self._client

    def get(self, ref: str) -> ContractVersion:
        """The contract version for ``ref``; the same object for the same reference."""
        found = self._found.get(ref)
        if found is None:
            found = self._found[ref] = self._load(ref)
        return found

    def close(self) -> None:
        """Close the connection pools of the client, if one was built."""
        if self._client is not None:
            self._client.close()
            self._client = None

    def _load(self, ref: str) -> ContractVersion:
        if self.uses_lock:
            return self._from_lock(ref)
        return self.client().get(ref)

    def _from_lock(self, ref: str) -> ContractVersion:
        from contractum.cache import Cache
        from contractum.contracts import ContractDeprecationWarning
        from contractum.errors import FrozenLockError, OfflineError
        from contractum.lock import load_lock
        from contractum.pull import read_locked

        lock = load_lock(self.lock_path)
        entry = lock.find(ref)
        if entry is None:
            message = f"{ref!r} is not pinned in {self.lock_path.name}"
            hint = f"pin it first: contractum pull {ref}"
            if self.frozen:
                raise FrozenLockError(message, hint=hint)
            raise OfflineError(f"{message}, and offline mode cannot resolve it", hint=hint)
        client = None if self.offline else self.client(lock.server)
        found = read_locked(
            entry,
            lock_dir=self.lock_path.parent,
            cache=(client.cache if client is not None else None) or Cache(),
            client=client,
            server=lock.server,
        )
        notice = found.deprecation_notice
        if notice is not None:
            warnings.warn(notice, ContractDeprecationWarning, stacklevel=2)
        return found


def redacted(text: str) -> str:
    """``text`` passed through the redactor of every live source still in use.

    The redaction module is loaded only by a live source, so when it is not loaded there is no
    source secret to remove and nothing is imported here.
    """
    redact = sys.modules.get("contractum.sources.live.redact")
    if redact is None:
        return text
    cleaned: str = redact.clean_all(text)
    return cleaned


def error_text(exc: ContractumError) -> str:
    """The message of ``exc`` and its hint, redacted, on one line."""
    hint = f" ({exc.hint})" if exc.hint else ""
    return redacted(f"{exc}{hint}")


class SourceConnections:
    """The live sources of one pytest session: one open connection per source text.

    ``get`` connects and signs in on the first request for a source and returns the same object
    afterwards. A source that failed to open fails again with the same error and is not tried
    again, so a wrong password costs one refused sign-in per session, not one per test.
    A source that closed itself (after a timeout whose cancel failed or hung) is never handed
    out again: the next request opens a new connection. ``close`` closes every connection.
    """

    def __init__(self) -> None:
        self._open: dict[str, LiveSource] = {}
        self._failed: dict[str, ContractumError] = {}

    def get(self, source: str) -> LiveSource:
        """The open live source for ``source`` (a URL or a saved source profile name)."""
        found = self._open.get(source)
        if found is not None and not getattr(found, "closed", False):
            return found
        self._open.pop(source, None)
        failed = self._failed.get(source)
        if failed is not None:
            raise failed.with_traceback(None)
        from contractum.errors import ContractumError
        from contractum.sources.live import connect

        try:
            opened = connect(source)
        except ContractumError as exc:
            self._failed[source] = _scrubbed(exc)
            raise
        try:
            _open_now(opened)
        except ContractumError as exc:
            # Scrubbed while the source, and with it its redactor, is still alive.
            self._failed[source] = _scrubbed(exc)
            _close_quietly(opened)
            raise
        self._open[source] = opened
        return opened

    def close(self) -> list[ContractumError]:
        """Close every connection; return the errors of the ones that did not close cleanly."""
        from contractum.errors import ContractumError

        opened = list(self._open.values())
        self._open.clear()
        errors: list[ContractumError] = []
        for source in opened:
            try:
                source.close()
            except ContractumError as exc:
                errors.append(exc)
        return errors


def _scrubbed(exc: ContractumError) -> ContractumError:
    """``exc`` with its message and hint passed through every live redactor, in place."""
    exc.args = (redacted(str(exc)),)
    if exc.hint is not None:
        exc.hint = redacted(exc.hint)
    return exc


def _open_now(source: LiveSource) -> None:
    """Connect and sign in now when the source can (it would otherwise do it on first use)."""
    opener = getattr(source, "open", None)
    if callable(opener):
        opener()


def _close_quietly(source: LiveSource) -> None:
    from contractum.errors import ContractumError

    try:
        source.close()
    except ContractumError:
        pass


def failure_text(report: Report, *, max_failures: int, max_checks: int = _MAX_CHECKS) -> str:
    """The report summary with the masked, bounded failing values under each check that has any.

    Every line of ``Report.summary_text`` is kept as it is; ``    row N: value`` lines follow the
    check they belong to. The values are the ones the engine already masked and bounded.
    """
    from contractum.report.text import sample_lines

    withheld = {
        f"{check.status} {check.id}": check for check in report.checks if check.status != "passed"
    }
    lines: list[str] = []
    for line in report.summary_text(max_checks=max_checks).split("\n"):
        lines.append(line)
        check = withheld.get(line.partition(": ")[0])
        if check is not None:
            lines.extend(f"    {sample}" for sample in sample_lines(check, max_failures))
    return "\n".join(lines)


def assert_conforms(
    data: object,
    contract: object,
    *,
    object: str | None = None,  # noqa: A002 - the public keyword reads naturally in tests
    max_failures: int = 5,
    mask: MaskMode = "auto",
    strict: bool = False,
    table: str | None = None,
    timeout: int | None = None,
    **options: Any,
) -> Report:
    """Assert that ``data`` conforms to ``contract``; return the report when it does.

    ``data`` is anything ``run_test`` reads: a file path, a data frame, an Arrow object or an open
    live source (from ``contractum.connect`` or the ``contractum_source`` fixture).
    ``contract`` is a ``ContractVersion`` (from the ``contractum_contract`` fixture or
    ``Client.get``), a document mapping, YAML or JSON text or a contract file path; reference
    strings are not resolved here. ``object`` selects the schema object, ``max_failures`` bounds
    the failing values shown per check and ``mask`` is ``auto``, ``all`` or ``none``. For a live
    source ``table`` names the table (the contract's physical name or name when None) and
    ``timeout`` limits the read to that many seconds; both are refused for other data. A failed
    check fails the assertion; a warning only does with ``strict=True``. A skipped check never
    does. Other keyword options are those of ``TestOptions`` (``extra``, ``sample``, ``limit``...).

    The ``AssertionError`` message is the report summary with the failing values; values of
    restricted columns are masked by the engine before they get anywhere near it.
    """
    from contractum.testing import TestOptions, run_test

    opts = TestOptions(
        object_name=object,
        max_failures=max_failures,
        mask=mask,
        strict=strict,
        table=table,
        timeout=timeout,
        **options,
    )
    report = run_test(contract, data, options=opts)
    if report.exit_code(strict=opts.strict, fail_on_skipped=opts.fail_on_skipped) != 0:
        raise AssertionError(failure_text(report, max_failures=opts.max_failures))
    return report


__all__ = [
    "ContractResolver",
    "SourceConnections",
    "assert_conforms",
    "error_text",
    "failure_text",
    "lock_path_of",
    "redacted",
]
