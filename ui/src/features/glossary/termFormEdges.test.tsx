// The term form's less common paths: the name rule, the technical spec fields and scope choice,
// the leave guard, a refused change check, the related-terms limit and failure,
// "Propose again" for another folder, and a change page whose term fails to load.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { RequestHandler } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { GlossaryTermProposal } from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import { NAME_RULE_MESSAGE } from "@/components/form/nameRule";
import { termFixture, termVersionFixture } from "@/test/glossary-fixtures";
import { http, HttpResponse } from "@/test/msw";
import { makeFolder, makeMe, renderApp, rootFolder } from "@/test/renderApp";
import { valuesOfVersion } from "./TermForm";

vi.setConfig({ testTimeout: 60000 });

afterEach(() => {
  tokenStore.clear();
});

const acme = makeFolder({
  id: "acme-id",
  slug: "acme",
  display_name: "Acme",
  path: "acme",
});
const ledger = makeFolder({
  id: "ledger-id",
  parent_id: "acme-id",
  kind: "team",
  slug: "ledger",
  display_name: "Ledger",
  path: "acme/ledger",
});
const folders = [rootFolder, acme, ledger];
const PROPOSER = [
  "folder:read",
  "glossary:read-approved",
  "glossary:read",
  "glossary:propose",
];

const problem = (status: number, detail: string) =>
  HttpResponse.json(
    { type: "urn:dc:problem:test", title: "Refused", status, detail },
    { status, headers: { "Content-Type": "application/problem+json" } },
  );

function render(
  path: string,
  { handlers = [] as RequestHandler[], me = makeMe() } = {},
) {
  const sent: GlossaryTermProposal[] = [];
  const view = renderApp(path, {
    folders,
    permissions: PROPOSER,
    me,
    handlers: [
      ...handlers,
      http.get("*/api/v1/glossary/similar", () =>
        HttpResponse.json({ items: [] }),
      ),
      http.get("*/api/v1/glossary/terms", () =>
        HttpResponse.json({
          items: [
            {
              id: "term-more",
              name: "Order",
              state: "approved",
            },
          ],
          next_cursor: null,
        }),
      ),
      http.post("*/api/v1/glossary/folders/:id/terms", async ({ request }) => {
        sent.push((await request.json()) as GlossaryTermProposal);
        return HttpResponse.json(termFixture(), { status: 201 });
      }),
      http.get("*/api/v1/glossary/terms/:id", () =>
        HttpResponse.json(termFixture()),
      ),
    ],
  });
  return { ...view, sent };
}

const nameBox = () => screen.findByRole("textbox", { name: "Name" });

describe("values of a version", () => {
  it("leaves empty what the form cannot offer", () => {
    const values = valuesOfVersion(
      termVersionFixture({
        format: null,
        unit: null,
        pii: false,
        classification: "top_secret",
        owner: { type: "robot", id: "r-1" },
        related_term_ids: ["hidden"],
      }),
      { folder_id: "acme-id" },
      "Robot",
    );
    expect(values).toMatchObject({
      format: "",
      unit: "",
      pii: "no",
      classification: "",
      owner: null,
      related: [],
    });
  });
});

describe("new term", () => {
  it("applies the name rule, sends the spec fields to the chosen folder", async () => {
    const user = userEvent.setup();
    const { sent } = render("/glossary/terms/new");
    const name = await nameBox();
    await user.type(name, "Total 😀");
    expect(screen.getByText(NAME_RULE_MESSAGE)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Submit for review" }));
    expect(await screen.findByText(/fields to submit/)).toBeVisible();
    await user.clear(name);
    await user.type(name, "Total");
    await user.type(screen.getByRole("textbox", { name: "Meaning" }), "Sum.");
    await user.selectOptions(
      screen.getByRole("combobox", { name: "Logical type" }),
      "string",
    );
    await user.type(screen.getByRole("textbox", { name: /^Format/ }), "uuid");
    await user.type(
      screen.getByRole("textbox", { name: /^Allowed values/ }),
      "A{Enter}",
    );
    await user.selectOptions(
      await screen.findByRole("combobox", { name: "Scope folder" }),
      "ledger-id",
    );
    await user.click(screen.getByRole("radio", { name: /Internal/ }));
    await user.click(screen.getByRole("radio", { name: "No" }));
    await user.click(screen.getByRole("button", { name: "Submit for review" }));
    await waitFor(() => {
      expect(sent).toHaveLength(1);
    });
    expect(sent[0]).toMatchObject({
      format: "uuid",
      allowed_values: ["A"],
      pii: false,
    });
  });

  it("keeps editing when the leave dialog is dismissed with Escape", async () => {
    const user = userEvent.setup();
    const { router } = render("/glossary/terms/new?folder=acme-id");
    await user.type(await nameBox(), "Draft");
    await user.click(screen.getByRole("button", { name: "Discard proposal" }));
    await screen.findByRole("dialog");
    await user.keyboard("{Escape}");
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    expect(router.state.location.pathname).toBe("/glossary/terms/new");
  });

  it("says no term matches when the related search fails", async () => {
    const user = userEvent.setup();
    render("/glossary/terms/new?folder=acme-id", {
      handlers: [
        http.get("*/api/v1/glossary/terms", () => problem(500, "Broken.")),
      ],
    });
    await nameBox();
    await user.type(
      screen.getByRole("combobox", { name: /^Related terms/ }),
      "or",
    );
    expect(
      (await screen.findAllByText("No approved terms match.")).length,
    ).toBeGreaterThan(0);
    expect(screen.queryByRole("option", { name: "Order" })).toBeNull();
  });

  it("says no approved terms match an empty answer", async () => {
    const user = userEvent.setup();
    let asked = 0;
    render("/glossary/terms/new?folder=acme-id", {
      handlers: [
        http.get("*/api/v1/glossary/terms", () => {
          asked += 1;
          return HttpResponse.json({ items: [], next_cursor: null });
        }),
      ],
    });
    await nameBox();
    await user.type(
      screen.getByRole("combobox", { name: /^Related terms/ }),
      "zz",
    );
    expect(
      (await screen.findAllByText("No approved terms match.")).length,
    ).toBeGreaterThan(0);
    expect(asked).toBe(1);
  });

  it("starts without a scope when the rejected proposal's folder is not offered", async () => {
    render("/glossary/terms/new?again=p-1", {
      handlers: [
        http.get("*/api/v1/glossary/proposals/:id", () =>
          HttpResponse.json({
            folder_id: "gone-id",
            proposal: termVersionFixture({
              state: "rejected",
              name: "Old name",
              related_term_ids: [],
            }),
          }),
        ),
      ],
    });
    expect(await nameBox()).toHaveValue("Old name");
    expect(
      await screen.findByRole("combobox", { name: "Scope folder" }),
    ).toHaveValue("");
  });

  it("starts empty when the proposal to repeat was not rejected", async () => {
    render("/glossary/terms/new?again=p-1", {
      handlers: [
        http.get("*/api/v1/glossary/proposals/:id", () =>
          HttpResponse.json({
            folder_id: "acme-id",
            proposal: termVersionFixture({ state: "approved" }),
          }),
        ),
      ],
    });
    expect(await nameBox()).toHaveValue("");
  });
});

describe("change a term", () => {
  const path = "/glossary/terms/term-1/edit";

  it("refuses a twenty-first related term", async () => {
    const user = userEvent.setup();
    const ids = Array.from({ length: 20 }, (_, n) => `r-${String(n)}`);
    render(path, {
      handlers: [
        http.get("*/api/v1/glossary/terms/:id", () =>
          HttpResponse.json(
            termFixture({
              related: ids.map((id) => ({
                id,
                name: `Term ${id}`,
                state: "approved",
              })),
              current_version: termVersionFixture({ related_term_ids: ids }),
            }),
          ),
        ),
      ],
    });
    await nameBox();
    await user.type(
      screen.getByRole("combobox", { name: /^Related terms/ }),
      "or",
    );
    await user.click(await screen.findByRole("option", { name: "Order" }));
    expect(await screen.findByText("You can add up to 20.")).toBeVisible();
    const chips = screen.getByRole("list", { name: "Related terms" });
    expect(within(chips).getAllByRole("listitem")).toHaveLength(20);
  });

  it.each([
    [
      "a conflict",
      () => problem(409, "A proposal already waits."),
      "A proposal already waits.",
    ],
    [
      "a lowered classification",
      () =>
        HttpResponse.json({
          change: "minor",
          reason_codes: [],
          classification_lowered: true,
          provisional_version: "1.1",
        }),
      "Only a Global admin can approve a lower classification.",
    ],
  ])("shows %s from the change check", async (_name, answer, text) => {
    const user = userEvent.setup();
    render(path, {
      handlers: [http.post("*/api/v1/glossary/terms/:id/change-check", answer)],
    });
    await user.type(await nameBox(), " two");
    expect(await screen.findByText(text)).toBeVisible();
  });

  it("changes a term that only has a proposal", async () => {
    render(path, {
      handlers: [
        http.get("*/api/v1/glossary/terms/:id", () =>
          HttpResponse.json(
            termFixture({
              current_version: null,
              proposal: termVersionFixture({ name: "Proposed name" }),
            }),
          ),
        ),
      ],
    });
    expect(await nameBox()).toHaveValue("Proposed name");
  });

  it("retries a term that failed to load", async () => {
    const user = userEvent.setup();
    let calls = 0;
    render(path, {
      handlers: [
        http.get("*/api/v1/glossary/terms/:id", () => {
          calls += 1;
          return calls === 1
            ? problem(500, "Broken.")
            : HttpResponse.json(termFixture());
        }),
      ],
    });
    await user.click(await screen.findByRole("button", { name: /Retry/ }));
    expect(await nameBox()).toHaveValue("Customer ID");
  });
});
