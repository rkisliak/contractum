"""The live-source docs cannot drift from the code: limits, hints, extras and honest claims.

``docs/user/live-sources.md`` repeats numbers, messages and package names that live in the code:
the bounds of ``sources/live/limits.py``, the missing-extra message the CLI prints, the system
library commands of ``PREFLIGHT_HINT`` and the database extras of ``pyproject.toml``. Every case
here renders the value from the code and looks for it in the docs, so changing one without the
other fails. The page also keeps its claims honest (Fabric only "where supported", Snowflake and
Databricks tested against simulations) and carries no planning ids.
"""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

import pytest
from unit.test_readme_quickstart import documented_commands, problems_with

from contractum.cli import _run
from contractum.sources.live import limits, sqlserver

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = PACKAGE_ROOT.parents[1]
LIVE = REPO_ROOT / "docs" / "user" / "live-sources.md"
GUIDE = REPO_ROOT / "docs" / "user" / "sdk-cli.md"
README = PACKAGE_ROOT / "README.md"
CONTRACT = PACKAGE_ROOT / "tests" / "fixtures" / "contracts" / "orders-nested.yaml"

DATABASE_ORDER = ("PostgreSQL", "SQL Server", "Snowflake", "Databricks")
# A source per kind and the driver module whose absence means the extra is missing. Blocking the
# full dotted name matters: an already imported parent package would satisfy the import otherwise.
MISSING_EXTRA_CASES = {
    "postgres": ("postgresql://analyst@db.example.com:5432/shop", "psycopg"),
    "sqlserver": ("sqlserver://analyst@sql.example.com:1433/shop", "mssql_python"),
    "snowflake": ("snowflake://ANALYST@myorg-myaccount/SHOP/SALES?auth=pat", "snowflake.connector"),
    "databricks": (
        "databricks://adb-1.7.azuredatabricks.net/main/sales?http_path=/sql/1.0/warehouses/a1",
        "databricks.sql",
    ),
}
PLANNING_ID = re.compile(
    r"\b(?:D|SRC|A|T|VAL|SDK|CLI)-\d{1,3}\b"  # decision, requirement, assumption, threat ids
    r"|\bPhase \d+"
    r"|\.planning/"
    r"|(?<![\w.-])\d{2}-\d{2}(?![\w.-])"  # plan ids such as 18-16 (dates have more digits)
)


def _read(path: Path) -> str:
    if not path.is_file():
        pytest.skip(f"{path.name} is not part of this checkout")
    return path.read_text(encoding="utf-8")


def section(text: str, heading: str) -> str:
    """The body under the heading ``heading``, up to the next heading of its level or higher."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        match = re.match(r"^(#+) (.*)$", line)
        if match and match.group(2).strip() == heading:
            level = len(match.group(1))
            body: list[str] = []
            for rest in lines[index + 1 :]:
                deeper = re.match(r"^(#+) ", rest)
                if deeper and len(deeper.group(1)) <= level:
                    break
                body.append(rest)
            return "\n".join(body)
    raise AssertionError(f"no heading {heading!r}")


def _table(text: str) -> list[list[str]]:
    """The cells of every Markdown table row in ``text`` (separator rows left out)."""
    rows = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("|") and not re.fullmatch(r"\|[\s|:-]+\|", stripped):
            rows.append([cell.strip() for cell in stripped.strip("|").split("|")])
    return rows


def rendered_limits() -> dict[str, tuple[str, str]]:
    """The limits table as the docs must show it: row label to (default, largest value)."""
    mib = limits.MAX_BYTES // (1024 * 1024)
    return {
        "Rows read": (f"{limits.DEFAULT_ROWS:,}", f"{limits.MAX_ROWS:,}"),
        "Data read": (f"{mib} MiB", f"{mib} MiB"),
        "Time to read the rows": (
            f"{limits.DEFAULT_TIMEOUT} seconds",
            f"{limits.MAX_TIMEOUT} seconds",
        ),
        "Time to connect and sign in": (
            f"{limits.CONNECT_TIMEOUT} seconds",
            f"{limits.CONNECT_TIMEOUT} seconds",
        ),
    }


def limit_phrases() -> dict[Path, list[str]]:
    """Sentences outside the table that repeat a limit, rendered from the constants."""
    mib = limits.MAX_BYTES // (1024 * 1024)
    return {
        LIVE: [
            f"default {limits.DEFAULT_TIMEOUT}, at most {limits.MAX_TIMEOUT}",
            f"reads the first {limits.DEFAULT_ROWS:,} rows",
            f"stops a wide table long before {limits.MAX_ROWS:,} rows",
            f"reaches\n{mib} MiB",
            f"Connecting gives up after {limits.CONNECT_TIMEOUT} seconds",
            f"waits at most {limits.CANCEL_GRACE:g} seconds for the cancel",
            f"stops it {sqlserver.TIMEOUT_GRACE}\nseconds after the time limit",
            f"Every\n  query also stops on the server after {limits.MAX_TIMEOUT} seconds",
            f"Every statement also stops on the server after {limits.MAX_TIMEOUT} seconds",
        ],
        GUIDE: [
            f"{limits.DEFAULT_ROWS:,} by default, at most {limits.MAX_ROWS:,}",
            f"default {limits.DEFAULT_TIMEOUT}, at most {limits.MAX_TIMEOUT}",
            f"`bytes` at {mib} MiB of data",
            f"{limits.DEFAULT_ROWS:,}, or the `--limit` value",
        ],
    }


def limit_problems(text: str, table: dict[str, tuple[str, str]]) -> list[str]:
    """Why the limits table of ``text`` differs from ``table`` (empty when it matches)."""
    found = {row[0]: (row[1], row[2]) for row in _table(section(text, "Limits and timeouts"))}
    problems = []
    for label, values in table.items():
        if found.get(label) != values:
            problems.append(f"{label}: docs {found.get(label)}, code {values}")
    return problems


def test_the_limits_table_equals_the_limits_module() -> None:
    assert limit_problems(_read(LIVE), rendered_limits()) == []


@pytest.mark.parametrize("path", [LIVE, GUIDE], ids=lambda p: p.name)
def test_every_repeated_limit_uses_the_constant(path: Path) -> None:
    text = _read(path)
    missing = [phrase for phrase in limit_phrases()[path] if phrase not in text]
    assert not missing, missing


def test_the_limit_check_fails_when_a_constant_changes() -> None:
    changed = rendered_limits()
    changed["Rows read"] = (f"{limits.DEFAULT_ROWS * 2:,}", changed["Rows read"][1])
    assert limit_problems(_read(LIVE), changed) == [
        f"Rows read: docs ('{limits.DEFAULT_ROWS:,}', '{limits.MAX_ROWS:,}'), "
        f"code ('{limits.DEFAULT_ROWS * 2:,}', '{limits.MAX_ROWS:,}')"
    ]


@pytest.mark.parametrize("extra", sorted(MISSING_EXTRA_CASES))
def test_the_missing_extra_message_is_quoted_as_the_cli_prints_it(
    extra: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source, driver = MISSING_EXTRA_CASES[extra]
    monkeypatch.setitem(sys.modules, driver, None)
    for name in ("PASSWORD", "TOKEN", "CLIENT_SECRET", "KEY_PASSPHRASE"):
        monkeypatch.setenv(f"CONTRACTUM_SOURCE_{name}", "not-a-real-secret")
    argv = ["test", "--contract-file", str(CONTRACT), "--source", source, "--table", "orders"]

    assert _run(argv) == 2
    error, hint = capsys.readouterr().err.strip().splitlines()
    docs = section(_read(LIVE), "Install a database extra")

    assert error.endswith(f"needs the optional extra contractum[{extra}]"), error
    assert error in docs, error
    # Contractum is not on PyPI: the hint installs from the release wheel, never by bare name.
    assert f'uv tool install "contractum[{extra}] @ $WHEEL"' in hint, hint
    assert "pip install 'contractum" not in hint, hint
    assert "not on PyPI" in hint, hint
    # The hint differs only in the extra's name, so the page quotes the PostgreSQL one.
    assert hint.replace(f"[{extra}]", "[postgres]") in docs, hint


def preflight_commands() -> list[str]:
    """The install commands and macOS settings that ``PREFLIGHT_HINT`` prints."""
    hint = sqlserver.PREFLIGHT_HINT
    commands = re.findall(r"((?:apt-get install|dnf install|apk add) [^()]+?) \(", hint)
    commands += re.findall(r"brew install \S+?(?=,)", hint)
    commands += re.findall(r'DYLD_LIBRARY_PATH="[^"]+"', hint)
    commands += re.findall(r"macOS \d+ or newer and OpenSSL \d+", hint)
    return commands


def test_the_sql_server_library_commands_equal_the_preflight_hint() -> None:
    commands = preflight_commands()
    assert len(commands) == 6, commands
    docs = section(_read(LIVE), "System libraries for SQL Server")
    missing = [command for command in commands if command not in docs]
    assert not missing, missing
    listed = re.findall(r"`((?:apt-get install|dnf install|apk add) [^`]+)`", docs)
    assert listed == commands[:3], "the docs list a command the hint does not print"


def database_extras() -> list[str]:
    """The extras that ``contractum[live]`` installs, read from ``pyproject.toml``."""
    extras = tomllib.loads((PACKAGE_ROOT / "pyproject.toml").read_text("utf-8"))["project"][
        "optional-dependencies"
    ]
    (live,) = extras["live"]
    names = re.fullmatch(r"contractum\[([a-z,]+)\]", live)
    assert names is not None, live
    return names.group(1).split(",")


def test_the_install_list_names_each_database_extra_once() -> None:
    extras = database_extras()
    assert sorted(extras) == ["databricks", "postgres", "snowflake", "sqlserver"]
    rows = _table(section(_read(LIVE), "Install a database extra"))
    cells = " ".join(cell for row in rows for cell in row)
    for extra in [*extras, "live"]:
        assert cells.count(f"`contractum[{extra}]`") == 1, extra
    assert [row[0] for row in rows[1:]] == [
        "PostgreSQL",
        "SQL Server, Azure SQL and Fabric",
        "Snowflake",
        "Databricks",
        "all four",
    ]


def test_the_sdk_guide_and_readme_name_every_database_extra() -> None:
    install = section(_read(GUIDE), "Install")
    assert "(live-sources.md" in install
    for extra in [*database_extras(), "live"]:
        assert f"| `{extra}` |" in install, extra
        assert f"`contractum[{extra}]`" in _read(README), extra


def test_the_sources_are_listed_in_the_same_order() -> None:
    text = _read(LIVE)
    headings = [
        line[3:]
        for line in text.splitlines()
        if line.startswith("## ")
        and line[3:] in {"SQL Server, Azure SQL and Fabric", "Snowflake", "Databricks"}
    ]
    assert headings == ["SQL Server, Azure SQL and Fabric", "Snowflake", "Databricks"]
    intro = text.split("\n## ", 1)[0]
    positions = [intro.find(name) for name in DATABASE_ORDER]
    assert -1 not in positions, positions
    assert positions == sorted(positions), positions


def test_the_page_claims_no_more_than_was_verified() -> None:
    text = _read(LIVE)
    sql_server = section(text, "SQL Server, Azure SQL and Fabric")
    assert "where\nsupported" in sql_server or "where supported" in sql_server
    assert "not been checked against a Fabric endpoint" in sql_server
    assert "SQL Server 2022" in sql_server
    for heading in ("Snowflake", "Databricks"):
        body = " ".join(section(text, heading).split())
        assert "tested against a faithful simulation" in body, heading
        assert "not against a live" in body, heading


@pytest.mark.parametrize("path", [LIVE, GUIDE, README], ids=lambda p: p.name)
def test_the_docs_carry_no_planning_ids(path: Path) -> None:
    found = [match.group(0) for match in PLANNING_ID.finditer(_read(path))]
    assert not found, found


def test_the_planning_id_scan_can_fail() -> None:
    for text in ("per D-22", "SRC-10 says", "since Phase 18", "plan 18-16", ".planning/x.md"):
        assert PLANNING_ID.search(text), text
    for text in ("2026-11-29", "1.0.0", "ODBC Driver 18", "pre-18", "sha256:ab-12"):
        assert not PLANNING_ID.search(text), text


def test_every_live_command_and_flag_exists() -> None:
    entries = documented_commands(LIVE)
    assert entries, "no contractum command lines found"
    failures = [f"{entry}: {why}" for entry in entries for why in problems_with(entry)]
    assert not failures, "\n".join(failures)


def test_documented_live_environment_variables_exist_in_the_code() -> None:
    source = "\n".join(
        file.read_text(encoding="utf-8")
        for file in (PACKAGE_ROOT / "src" / "contractum").rglob("*.py")
        if "_generated" not in file.parts
    )
    in_code = set(re.findall(r"CONTRACTUM_[A-Z0-9_]+", source))
    documented = set(re.findall(r"CONTRACTUM_[A-Z0-9_]+", _read(LIVE)))
    # A saved profile's variable is built from its name: CONTRACTUM_SOURCE_<NAME>_<SECRET>.
    per_profile = re.compile(
        r"CONTRACTUM_SOURCE_(?:<NAME>|[A-Z0-9_]+?)_(?:PASSWORD|TOKEN|CLIENT_SECRET|KEY_PASSPHRASE)"
    )
    unknown = {name for name in documented - in_code if not per_profile.fullmatch(name)}
    assert not unknown, sorted(unknown)
