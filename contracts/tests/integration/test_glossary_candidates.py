"""Glossary candidates end to end: published contracts, one detector pass, the trimmed reads.

Two Team folders under one Organization each publish a contract with ``customer_email``: one
pass gives one open candidate. A reader of both folders sees both evidence rows, a reader of one
folder sees one, an outsider gets an empty page and the 404. A hidden and an unknown candidate
answer equal 404 bodies (apart from the per-request id). A single contract gives no
candidate (minimum support 2).
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import pytest

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]

CANDIDATES = "/api/v1/glossary/candidates"
UNKNOWN = "019aaaaa-aaaa-7aaa-8aaa-aaaaaaaaaaaa"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def document(odcs_id: str, table: str, columns: list[tuple[str, str]]) -> bytes:
    lines = [
        "apiVersion: v3.2.0",
        "kind: DataContract",
        f"id: {odcs_id}",
        'version: "1.0.0"',
        "status: active",
        f"name: {table.title()}",
        "schema:",
        f"  - name: {table}",
        "    properties:",
    ]
    for name, logical in columns:
        lines += [f"      - name: {name}", f"        logicalType: {logical}"]
        lines += ["        examples:", "          - secret-sample-value"]
    return ("\n".join(lines) + "\n").encode()


async def published(stack: Any, folder: str, body: bytes) -> str:
    contract_id, draft_id, etag = await stack.create_contract(folder, body)
    response = await stack.publish(contract_id, draft_id, etag)
    assert response.status_code == 201, response.text
    return str(contract_id)


async def detect(stack: Any) -> None:
    await stack.contracts_app.state.candidate_detector.pass_once()


async def listing(stack: Any, token: str, **params: Any) -> dict[str, Any]:
    response = await stack.client.get(CANDIDATES, headers=bearer(token), params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def test_two_contracts_give_one_candidate_trimmed_to_the_caller(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        other_team = await stack.team_in_org(chain.org, "other")
        first = await published(
            stack,
            chain.team,
            document("urn:c:a", "customers", [("customer_email", "string"), ("id", "integer")]),
        )
        second = await published(
            stack, other_team, document("urn:c:b", "orders", [("CustomerEmail", "string")])
        )
        await detect(stack)

        both, both_id = stack.token("both-reader")
        one, one_id = stack.token("one-reader")
        outsider, _ = stack.token("outsider")
        stack.grant_sql(both_id, "team_reader", chain.team)
        stack.grant_sql(both_id, "team_reader", other_team)
        stack.grant_sql(one_id, "team_reader", chain.team)

        page = await listing(stack, both)
        assert set(page) == {"items", "next_cursor"}  # no count, no total
        [item] = page["items"]
        assert item["state"] == "open"
        assert item["partition_folder_id"] == chain.org
        assert item["logical_type"] == "string"
        assert item["sample_keys"] == ["customer email"]
        assert item["label"] in {"customer_email", "CustomerEmail"}

        detail = (await stack.client.get(f"{CANDIDATES}/{item['id']}", headers=bearer(both))).json()
        assert {row["contract_id"] for row in detail["evidence"]} == {first, second}
        assert "secret-sample-value" not in str(detail)

        # A reader of one folder sees the candidate with its own folder's evidence only.
        [only] = (await listing(stack, one))["items"]
        assert only["label"] == "customer_email"
        one_detail = await stack.client.get(f"{CANDIDATES}/{item['id']}", headers=bearer(one))
        assert [row["contract_id"] for row in one_detail.json()["evidence"]] == [first]
        assert [row["folder_id"] for row in one_detail.json()["evidence"]] == [chain.team]

        # An outsider: an empty page, and hidden answers exactly like unknown.
        assert (await listing(stack, outsider)) == {"items": [], "next_cursor": None}
        hidden = await stack.client.get(f"{CANDIDATES}/{item['id']}", headers=bearer(outsider))
        unknown = await stack.client.get(f"{CANDIDATES}/{UNKNOWN}", headers=bearer(outsider))
        assert hidden.status_code == unknown.status_code == 404
        strip = ("instance", "request_id")  # per-request fields, never about the candidate
        assert {k: v for k, v in hidden.json().items() if k not in strip} == {
            k: v for k, v in unknown.json().items() if k not in strip
        }

        # The admin sees it too, and filters and states narrow the page.
        assert len((await listing(stack, stack.admin_token, q="email"))["items"]) == 1
        assert (await listing(stack, stack.admin_token, q="nothing-like-it"))["items"] == []
        assert (await listing(stack, stack.admin_token, state="dismissed"))["items"] == []
        filtered = await listing(stack, stack.admin_token, partition_folder_id=chain.team)
        assert filtered["items"] == []

        # A second pass changes nothing: the contracts are unchanged.
        await detect(stack)
        assert len((await listing(stack, stack.admin_token))["items"]) == 1


async def test_a_single_contract_gives_no_candidate(make_stack: MakeStack) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        await published(
            stack,
            chain.team,
            document("urn:c:solo", "solo", [("customer_email", "string"), ("email", "string")]),
        )
        await detect(stack)
        assert (await listing(stack, stack.admin_token)) == {"items": [], "next_cursor": None}


async def test_paging_and_bad_cursors(make_stack: MakeStack) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        other_team = await stack.team_in_org(chain.org, "other")
        columns = [("alpha_code", "string"), ("beta_code", "string"), ("gamma_code", "string")]
        await published(stack, chain.team, document("urn:c:p1", "t1", columns))
        await published(stack, other_team, document("urn:c:p2", "t2", columns))
        await detect(stack)

        first = await listing(stack, stack.admin_token, limit=2)
        assert len(first["items"]) == 2
        assert first["next_cursor"]
        rest = await listing(stack, stack.admin_token, limit=2, cursor=first["next_cursor"])
        assert len(rest["items"]) == 1
        assert rest["next_cursor"] is None
        ids = [i["id"] for i in first["items"] + rest["items"]]
        assert ids == sorted(ids)

        for bad in ("nope", "Zzz", first["next_cursor"] + "A"):
            response = await stack.client.get(
                CANDIDATES, headers=bearer(stack.admin_token), params={"cursor": bad}
            )
            assert response.status_code == 422, response.text
        assert (await stack.client.get(CANDIDATES)).status_code == 401
        assert (await stack.client.get(f"{CANDIDATES}/{UNKNOWN}")).status_code == 401
        nul = await stack.client.get(
            CANDIDATES, headers=bearer(stack.admin_token), params={"q": "a\x00b"}
        )
        assert nul.status_code == 422


async def test_each_candidate_is_listed_by_its_own_evidence(make_stack: MakeStack) -> None:
    """The list checks the listed candidate's evidence, not any evidence row of the database.

    Two candidates in one Organization and one in another: ``q`` that matches one candidate's
    column lists that candidate only, and a reader of the first Organization's Team lists the
    two candidates it has evidence for, never the other Organization's one.
    """
    async with make_stack() as stack:
        chain = await stack.chain()
        other_team = await stack.team_in_org(chain.org, "other")
        columns = [("customer_email", "string"), ("order_total", "number")]
        await published(stack, chain.team, document("urn:c:e1", "customers", columns))
        await published(
            stack,
            other_team,
            document("urn:c:e2", "orders", [("CustomerEmail", "string"), ("OrderTotal", "number")]),
        )
        elsewhere = await stack.chain()
        elsewhere_team = await stack.team_in_org(elsewhere.org, "other")
        invoice = [("invoice_number", "string")]
        await published(stack, elsewhere.team, document("urn:c:i1", "invoices", invoice))
        await published(stack, elsewhere_team, document("urn:c:i2", "bills", invoice))
        await detect(stack)

        everything = (await listing(stack, stack.admin_token))["items"]
        by_key = {item["sample_keys"][0]: item["id"] for item in everything}
        assert set(by_key) == {"customer email", "order total", "invoice number"}

        for q, key in (("order_total", "order total"), ("CustomerEmail", "customer email")):
            matched = (await listing(stack, stack.admin_token, q=q))["items"]
            assert [item["id"] for item in matched] == [by_key[key]]

        reader, reader_id = stack.token("one-org-reader")
        stack.grant_sql(reader_id, "team_reader", chain.team)
        seen = (await listing(stack, reader))["items"]
        assert {item["id"] for item in seen} == {by_key["customer email"], by_key["order total"]}
        assert (await listing(stack, reader, q="invoice"))["items"] == []
