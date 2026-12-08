"""A draft dry-run needs ``ruleset:read`` as well as ``ruleset:dry-run`` (D-08).

No shipped role holds the dry-run permission without the read permission, so the test grants it
to the Team Editor role for the run: the visibility of a draft is its own permission and is never
implied by the permission to run it.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import Any

import pytest
from dc_auth import roles
from dc_auth.roles import Role

from .test_batch_evaluate import draft_set, dry_run_body, dry_run_url, item
from .test_runs import as_yaml, auth, contract, setup

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]


async def test_a_caller_who_may_dry_run_but_not_read_the_rule_set_cannot_dry_run_its_draft(
    make_stack: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = dict(roles.ROLE_PERMISSIONS)
    assert "ruleset:read" not in held[Role.TEAM_EDITOR]
    held[Role.TEAM_EDITOR] = held[Role.TEAM_EDITOR] | {"ruleset:dry-run"}
    monkeypatch.setattr(roles, "ROLE_PERMISSIONS", MappingProxyType(held))
    async with make_stack() as stack:
        chain, pam, _ted, _ = await setup(stack)
        rule_set_id = await draft_set(stack, chain.org, pam)
        runner, runner_id = stack.token("dry-runner")
        stack.grant_sql(runner_id, "team_editor", chain.org)
        payload = dry_run_body(chain.org, [item(chain.team, as_yaml(contract("id", "id")))])

        refused = await stack.client.post(
            dry_run_url(rule_set_id), json=payload, headers=auth(runner)
        )

        assert refused.status_code == 404, refused.text
