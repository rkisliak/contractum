"""Structure of the generated CLI and SDK API reference pages (scripts/gen_reference.py).

The byte-for-byte comparison with the committed pages is the ``--check`` step in the sdk-lint CI
job (it runs on the locked click). These tests stay structural, because the newest-releases job
resolves newer click versions whose usage text may differ.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import click
import pytest

import contractum
from contractum.cli import cli

pytestmark = pytest.mark.unit

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "gen_reference.py"


@pytest.fixture(scope="module")
def gen() -> ModuleType:
    spec = importlib.util.spec_from_file_location("gen_reference_under_test", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _headings(page: str, level: int) -> list[str]:
    prefix = "#" * level + " `"
    return [line[len(prefix) : -1] for line in page.splitlines() if line.startswith(prefix)]


def _block_after(page: str, heading: str) -> list[str]:
    """The lines of the first fenced block after ``heading``."""
    lines = page.splitlines()
    start = lines.index(heading)
    opening = next(i for i in range(start + 1, len(lines)) if lines[i].startswith("```"))
    closing = lines.index("```", opening + 1)
    return [lines[opening], *lines[opening + 1 : closing]]


def _is_error(name: str) -> bool:
    obj = getattr(contractum, name, None)
    return isinstance(obj, type) and issubclass(obj, Exception)


@pytest.fixture(scope="module")
def sdk_page(gen: ModuleType) -> str:
    page: str = gen.render_sdk_api(gen.public_names())
    return page


def test_sdk_page_is_plain_markdown(sdk_page: str) -> None:
    # Site-only syntax shows as raw text on GitHub: no mkdocstrings block, admonition or tab.
    for line in sdk_page.splitlines():
        assert not line.lstrip().startswith((":::", "!!!", "???", "===", "--8<--"))
    assert "_generated" not in sdk_page
    assert sdk_page.count("```") % 2 == 0


def test_every_public_name_has_a_heading_and_a_signature(gen: ModuleType, sdk_page: str) -> None:
    names = sorted(set(contractum.__all__) - {"__version__"})
    assert gen.public_names() == names
    assert sorted(_headings(sdk_page, 3)) == names
    for name in names:
        block = _block_after(sdk_page, f"### `{name}`")
        assert block[0] == "```python"
        obj = getattr(contractum, name)
        expected = f"class {name}" if isinstance(obj, type) else f"def {name}("
        assert any(line.startswith(expected) for line in block[1:]), (name, block)


def test_sdk_page_groups_functions_classes_and_errors(sdk_page: str) -> None:
    groups = [line for line in sdk_page.splitlines() if line.startswith("## ")]
    assert groups == ["## Functions", "## Classes", "## Errors"]
    order = _headings(sdk_page, 3)
    assert order[:4] == ["connect", "run_test", "compare", "assert_conforms"]
    assert order[4] == "Client"
    errors = [name for name in order if _is_error(name)]
    assert errors[0] == "ContractumError"
    assert errors[1:] == sorted(errors[1:])
    assert order[-len(errors) :] == errors


def test_errors_table_names_every_error_with_its_base(sdk_page: str) -> None:
    error_names = sorted(name for name in contractum.__all__ if _is_error(name))
    rows = {
        line.split("`")[1]: line
        for line in sdk_page.splitlines()
        if line.startswith("| [`") and "](#" in line
    }
    assert sorted(rows) == error_names
    assert "| `Exception` |" in rows["ContractumError"]
    for name in error_names:
        if name != "ContractumError":
            assert "| `ContractumError` |" in rows[name]
            assert f"(#{name.lower()})" in rows[name]


def test_classes_list_their_methods_properties_and_fields(sdk_page: str) -> None:
    methods = _headings(sdk_page, 4)
    for method in ("Client.get", "Client.whoami", "Client.from_env", "ContractVersion.test"):
        assert method in methods
    assert "Report.exit_code" in methods
    assert not any(name.split(".")[1].startswith("_") for name in methods)
    assert "- `url` (`str`): The server URL this client talks to." in sdk_page
    assert _block_after(sdk_page, "#### `Client.from_env`")[1] == "@classmethod"
    options = _block_after(sdk_page, "### `TestOptions`")
    assert options[1] == "class TestOptions(pydantic.BaseModel):"
    # An alias imported only for type checking is expanded to the values it accepts.
    assert '    mask: Literal["auto", "all", "none"] = "auto"' in options
    assert "    seed: int = 0  # >= 0" in options
    version = _block_after(sdk_page, "### `ContractVersion`")
    assert version[1] == "@dataclass(frozen=True)"
    server_error = _block_after(sdk_page, "### `ServerError`")
    assert "    status: int" in server_error
    assert any(line.startswith("    def __init__(") for line in server_error)


def test_signatures_are_stable_text(sdk_page: str) -> None:
    # Defaults never show an object address, and long signatures wrap one parameter per line.
    assert " at 0x" not in sdk_page
    assert "<built-in" not in sdk_page
    assert "sleep: Callable[[float], None] = time.sleep," in sdk_page
    for line in sdk_page.splitlines():
        if line.lstrip().startswith("def "):
            assert len(line) <= 88


def test_sdk_page_renders_the_same_twice(gen: ModuleType, sdk_page: str) -> None:
    assert gen.render_sdk_api(gen.public_names()) == sdk_page


def test_type_text_does_not_depend_on_repr(gen: ModuleType) -> None:
    import collections.abc
    from typing import Annotated, Any, Literal, Optional, Union

    assert gen._type_text(Annotated[int, "meta"]) == "int"
    assert gen._type_text(Optional[str]) == "str | None"  # noqa: UP045
    assert gen._type_text(Union[int, str]) == "int | str"  # noqa: UP007
    assert gen._type_text(Literal["a", 1, False]) == 'Literal["a", 1, False]'
    assert gen._type_text(dict[str, list[Any]]) == "dict[str, list[Any]]"
    assert gen._type_text(collections.abc.Callable[[float], None]) == "Callable[[float], None]"
    assert gen._type_text(tuple[int, ...]) == "tuple[int, ...]"
    assert gen._type_text(Path) == "Path"


def test_annotation_expands_only_aliases(gen: ModuleType) -> None:
    from typing import Literal

    namespace = {"Mode": Literal["x", "y"], "Thing": Path}
    assert gen._annotation("Mode | None", namespace) == 'Literal["x", "y"] | None'
    assert gen._annotation("Thing | Mode", namespace) == 'Thing | Literal["x", "y"]'
    # Quoted literals and dotted names are left alone.
    assert gen._annotation("Literal['Mode'] | x.Mode", namespace) == 'Literal["Mode"] | x.Mode'


def test_values_are_rendered_without_addresses(gen: ModuleType) -> None:
    import time

    assert gen._value("a") == '"a"'
    assert gen._value("it's") == '"it\'s"'
    assert gen._value('say "hi"') == "'say \"hi\"'"
    assert gen._value(()) == "()"
    assert gen._value(time.sleep) == "time.sleep"
    assert gen._value(len) == "len"
    assert gen._value(object()) == "..."
    assert gen._container_type(frozenset({"b", "a"})) == "frozenset[str]"


def test_docstrings_become_markdown(gen: ModuleType) -> None:
    def sample() -> None:
        """Read ``x`` from <dir>, see https://example.com.

        - one item
          continued
        - two

        Example::

            code line
        """

    assert gen._doc_blocks(sample) == [
        "Read `x` from &lt;dir>, see `https://example.com`.",
        "- one item continued\n- two",
        "Example:",
        "```text\ncode line\n```",
    ]
    assert gen._summary(sample).startswith("Read `x`")

    class Child(contractum.AuthError):
        pass

    # A class without its own docstring does not inherit the base class text.
    assert gen._doc_blocks(Child) == []


def test_sdk_page_header(gen: ModuleType) -> None:
    page = gen.render_sdk_api(["Client"])
    assert page.startswith("# SDK API reference\n")
    assert gen.GENERATED_NOTE in page
    assert page.endswith("\n")
    assert not page.endswith("\n\n")
    assert "## Errors" not in page
    assert "## Functions" not in page


def test_every_command_is_a_heading(gen: ModuleType) -> None:
    page = gen.render_cli(cli)
    headings = {
        line.split("`")[1] for line in page.splitlines() if line.startswith("#") and "`" in line
    }
    ctx = click.Context(cli, info_name="contractum")
    names = cli.list_commands(ctx)
    assert names
    for name in names:
        assert f"contractum {name}" in headings
    config = cli.get_command(ctx, "config")
    assert isinstance(config, click.Group)
    sub = config.list_commands(click.Context(config, info_name="config", parent=ctx))
    assert sub
    for name in sub:
        assert f"contractum config {name}" in headings


def test_cli_page_tables_escape_pipes_once(gen: ModuleType) -> None:
    page = gen.render_cli(cli)
    assert page.startswith("# CLI reference\n")
    assert gen.GENERATED_NOTE in page
    assert "\\\\|" not in page
    assert page.endswith("\n")
    assert not page.endswith("\n\n")


def test_render_pages_targets_both_reference_pages(gen: ModuleType) -> None:
    pages = gen.render_pages()
    assert set(pages) == {gen.CLI_PAGE, gen.SDK_API_PAGE}
    assert all(path.parent == gen.REFERENCE_DIR for path in pages)


def test_check_mode_detects_a_stale_page_without_writing(gen: ModuleType, tmp_path: Path) -> None:
    target = tmp_path / "cli.md"
    target.write_text("old\n", encoding="utf-8")
    assert gen.write_or_check({target: "new\n"}, check=True) == 1
    assert target.read_text(encoding="utf-8") == "old\n"
    missing = tmp_path / "missing.md"
    assert gen.write_or_check({missing: "new\n"}, check=True) == 1
    assert not missing.exists()


def test_check_mode_passes_on_equal_bytes(gen: ModuleType, tmp_path: Path) -> None:
    target = tmp_path / "nested" / "sdk-api.md"
    assert gen.write_or_check({target: "same\n"}, check=False) == 0
    assert target.read_bytes() == b"same\n"
    assert gen.write_or_check({target: "same\n"}, check=True) == 0


def test_help_text_urls_become_code_spans(gen: ModuleType) -> None:
    paragraphs = gen._help_paragraphs(
        "Set it, for example: x set url https://contractum.example.com.\n\n"
        "\b\nSee `https://kept.example` and <https://auto.example>.\fhidden"
    )
    assert paragraphs == [
        "Set it, for example: x set url `https://contractum.example.com`.",
        "See `https://kept.example` and <https://auto.example>.",
    ]


def _option_row(gen: ModuleType, option: click.Option) -> list[str]:
    command = click.Command("cmd", params=[option])
    page: str = gen.render_cli(command, prog_name="x")
    row = next(line for line in page.splitlines() if line.startswith(f"| `{option.opts[0]}`"))
    return [cell.strip() for cell in row.split("|")[1:-1]]


def test_required_option_says_required(gen: ModuleType) -> None:
    row = _option_row(gen, click.Option(["--contract"], metavar="REF", required=True))
    assert row[1:3] == ["`REF`", "required"]


def test_flag_pair_names_its_default_side(gen: ModuleType) -> None:
    on = click.Option(["--samples/--no-samples"], default=True)
    off = click.Option(["--gitattributes/--no-gitattributes"], default=False)
    assert _option_row(gen, on)[1:3] == ["flag", "`--samples`"]
    assert _option_row(gen, off)[1:3] == ["flag", "`--no-gitattributes`"]
    assert _option_row(gen, click.Option(["--strict"], is_flag=True))[1:3] == ["flag", ""]


def test_range_follows_the_metavar(gen: ModuleType) -> None:
    days = click.Option(["--sunset-within"], metavar="DAYS", type=click.IntRange(min=0))
    count = click.Option(["--seed"], type=click.IntRange(min=0), default=0, show_default=True)
    assert _option_row(gen, days)[1] == "`DAYS`, >= 0"
    assert _option_row(gen, count)[1:3] == ["`INTEGER`, >= 0", "`0`"]
    assert _option_row(gen, click.Option(["--token"], metavar="-"))[1] == "`-`"


def test_epilog_is_rendered_after_the_help(gen: ModuleType) -> None:
    command = click.Command("cmd", help="Do it.", epilog="KEY is one of `url`.")
    page: str = gen.render_cli(command, prog_name="x")
    assert page.index("Do it.") < page.index("KEY is one of `url`.")


def test_help_text_identifiers_become_code_spans(gen: ModuleType) -> None:
    paragraphs = gen._help_paragraphs(
        "Use --profile NAME, for example: contractum --profile prod config set url "
        "https://c.example\n\n"
        "REF is [FOLDER-PATH:]ODCS-ID-OR-UUID[@latest|@preview|@X.Y.Z]; with --frozen read "
        "contractum.lock and add -text to .gitattributes.\n\n"
        "Set CONTRACTUM_TOKEN or a postgresql://USER@HOST:5432/DATABASE URL or [sources.NAME], "
        'quote "a.b".c, use physicalName and the keyring service contractum-source.\n\n'
        "Write to stdout with - (no table); marked with *; the value must be '-'. "
        "Keep `--as-is` and pull-request words."
    )
    assert paragraphs == [
        "Use `--profile NAME`, for example: "
        "`contractum --profile prod config set url https://c.example`",
        "REF is `[FOLDER-PATH:]ODCS-ID-OR-UUID[@latest|@preview|@X.Y.Z]`; with `--frozen` read "
        "`contractum.lock` and add `-text` to `.gitattributes`.",
        "Set `CONTRACTUM_TOKEN` or a `postgresql://USER@HOST:5432/DATABASE` URL or "
        '`[sources.NAME]`, quote `"a.b".c`, use `physicalName` and the keyring service '
        "`contractum-source`.",
        "Write to stdout with `-` (no table); marked with `*`; the value must be `-`. "
        "Keep `--as-is` and pull-request words.",
    ]


def test_cli_page_marks_compare_contract_required(gen: ModuleType) -> None:
    page = gen.render_cli(cli)
    section = page.split("### `contractum compare`", 1)[1].split("\n### ", 1)[0]
    assert "| `--contract` | `REF` | required |" in section
