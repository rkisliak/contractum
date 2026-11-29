"""Only ``gate.py`` executes statements: no other module under ``contractum.sources.live`` may.

The scan reads every module with ``ast`` and fails on any attribute named ``execute``,
``executemany`` or ``execute_async`` (called or not) and on ``getattr(x, "execute")`` outside
``gate.py``, so a new adapter cannot reach a driver around the statement gate.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import contractum.sources.live as live

_EXECUTE = frozenset({"execute", "executemany", "execute_async"})
_GATE = "gate.py"


def _offences(root: Path) -> list[str]:
    """Every ``path:line`` under ``root`` (except gate.py) that reaches an execute method."""
    found: list[str] = []
    for path in sorted(root.rglob("*.py")):
        if path.relative_to(root).as_posix() == _GATE:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if _reaches_execute(node):
                found.append(f"{path.relative_to(root).as_posix()}:{getattr(node, 'lineno', 0)}")
    return found


def _reaches_execute(node: ast.AST) -> bool:
    if isinstance(node, ast.Attribute):
        return node.attr in _EXECUTE
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        if node.func.id == "getattr" and len(node.args) >= 2:
            name = node.args[1]
            return isinstance(name, ast.Constant) and name.value in _EXECUTE
    return False


def test_only_the_gate_executes_statements_in_the_real_tree() -> None:
    root = Path(live.__file__).parent

    assert (root / _GATE).is_file()
    assert _offences(root) == []


@pytest.mark.parametrize(
    "body",
    [
        "def run(cursor):\n    cursor.execute('DROP TABLE t')\n",
        "def run(cursor):\n    cursor.executemany('INSERT INTO t VALUES (%s)', [(1,)])\n",
        "async def run(cursor):\n    await cursor.execute_async('SELECT 1')\n",
        "def run(conn):\n    send = conn.execute\n    send('SELECT 1')\n",
        "def run(cursor):\n    getattr(cursor, 'execute')('SELECT 1')\n",
    ],
)
def test_the_scan_catches_a_planted_execute(tmp_path: Path, body: str) -> None:
    (tmp_path / _GATE).write_text("def execute_readonly(cursor):\n    cursor.execute('x')\n")
    adapter = tmp_path / "nested" / "adapter.py"
    adapter.parent.mkdir()
    adapter.write_text(body, encoding="utf-8")

    assert _offences(tmp_path) == ["nested/adapter.py:2"]


def test_the_scan_allows_the_gate_and_fetch_calls(tmp_path: Path) -> None:
    (tmp_path / _GATE).write_text("def execute_readonly(cursor):\n    cursor.execute('x')\n")
    (tmp_path / "adapter.py").write_text(
        "def run(cursor):\n    return cursor.fetchall(), getattr(cursor, 'rowcount')\n",
        encoding="utf-8",
    )

    assert _offences(tmp_path) == []
