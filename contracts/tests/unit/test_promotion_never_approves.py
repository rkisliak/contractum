"""T-23-23: nothing on the candidate path calls a term approval."""

from __future__ import annotations

import ast
from pathlib import Path

import dc_contracts
import pytest

pytestmark = pytest.mark.unit

ROOT = Path(dc_contracts.__file__).parent
CANDIDATE_MODULES = (
    "api/glossary_candidates.py",
    "glossary/candidates.py",
    "glossary/candidate_actions.py",
    "glossary/detector.py",
)


@pytest.mark.parametrize("module", CANDIDATE_MODULES)
def test_no_candidate_module_names_an_approval(module: str) -> None:
    tree = ast.parse((ROOT / module).read_text(encoding="utf-8"))
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    names |= {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    names |= {node.name for node in ast.walk(tree) if isinstance(node, ast.alias)}
    assert not names & {"approve_proposal", "approve_glossary_proposal"}
