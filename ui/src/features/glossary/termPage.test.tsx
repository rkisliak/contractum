// The term page through the real router: the header facts and badges, the notices that apply,
// the Overview cards (with every empty optional field left out), the ODCS column preview and the
// tab navigation.
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { GlossaryTerm } from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import { termFixture, termVersionFixture } from "@/test/glossary-fixtures";
import { http, HttpResponse } from "@/test/msw";
import { makeFolder, renderApp, rootFolder } from "@/test/renderApp";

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
const folders = [rootFolder, acme];
const READER = ["folder:read", "glossary:read-approved"];
const STEWARD = [...READER, "glossary:read", "glossary:approve"];

const NAMES: Record<string, string> = {
  "local:ada": "Ada Lovelace",
  "local:bob": "Bob Stone",
  "local:eve": "Eve Park",
};

function renderTerm(
  term: GlossaryTerm,
  { permissions = READER, path = "/glossary/terms/term-1" } = {},
) {
  return renderApp(path, {
    folders,
    permissions,
    handlers: [
      http.get("*/api/v1/glossary/terms/:id", () => HttpResponse.json(term)),
      http.post("*/api/v1/identity/principals/names", async ({ request }) => {
        const body = (await request.json()) as { ids: string[] };
        return HttpResponse.json({
          items: body.ids
            .filter((id) => id in NAMES)
            .map((id) => ({ id, display_name: NAMES[id] })),
        });
      }),
    ],
  });
}

async function heading() {
  return screen.findByRole("heading", { level: 1, name: "Customer ID" });
}

describe("term page header", () => {
  it("shows the badges and the fact row Owner, Scope and Review by", async () => {
    renderTerm(termFixture());
    await heading();
    expect(
      await screen.findByText("Owner Ada Lovelace", { exact: false }),
    ).toBeVisible();
    const facts = screen.getByText("Owner Ada Lovelace").closest("p");
    expect(facts).toHaveTextContent(
      "Owner Ada Lovelace·acme·Review by 1 Dec 2099",
    );
    const header = screen.getByRole("heading", { level: 1 }).parentElement;
    if (!header?.parentElement) throw new Error("no header row");
    const badges = within(header.parentElement);
    expect(badges.getByText("Approved")).toBeVisible();
    expect(badges.getByText("Version 1.0")).toBeVisible();
    expect(badges.getByText("Internal")).toBeVisible();
    expect(badges.getByText("PII")).toBeVisible();
    expect(badges.queryByText("Review overdue")).toBeNull();
  });

  it("names Root as Company-wide and leaves out an unset review date", async () => {
    renderTerm(termFixture({ folder_id: rootFolder.id, review_by: null }));
    await heading();
    const facts = (await screen.findByText("Owner Ada Lovelace")).closest("p");
    expect(facts).toHaveTextContent(/^Owner Ada Lovelace·Company-wide$/);
  });

  it("offers Overview and Versions as tabs", async () => {
    renderTerm(termFixture());
    await heading();
    const tabs = screen.getByRole("navigation", { name: "Term sections" });
    expect(
      within(tabs).getByRole("link", { name: "Overview" }),
    ).toHaveAttribute("aria-current", "page");
    expect(
      within(tabs).getByRole("link", { name: "Versions" }),
    ).toHaveAttribute("href", "/glossary/terms/term-1/versions");
  });
});

describe("term page notices", () => {
  it("shows no notice for an approved term that is up to date", async () => {
    renderTerm(termFixture());
    await heading();
    await screen.findByRole("region", { name: "Meaning" });
    expect(screen.queryByText(/waiting for review/)).toBeNull();
    expect(screen.queryByText(/Review overdue since/)).toBeNull();
    expect(screen.queryByText("This term is deprecated")).toBeNull();
  });

  it("names a waiting change with its version, proposer and date", async () => {
    renderTerm(
      termFixture({
        pending_proposal: {
          version_id: "v-2",
          version: "1.1",
          proposed_by: "local:eve",
          proposed_at: "2026-12-01T09:00:00Z",
        },
      }),
      { permissions: STEWARD },
    );
    expect(
      await screen.findByText("A change to this term is waiting for review"),
    ).toBeVisible();
    expect(
      await screen.findByText(
        "Version 1.1 proposed by Eve Park on 1 Dec 2026.",
      ),
    ).toBeVisible();
  });

  it("does not call a new term's own proposal a waiting change", async () => {
    renderTerm(
      termFixture({
        state: "proposed",
        current_version: null,
        stable_url: null,
        review_by: null,
        proposal: termVersionFixture({ state: "proposed", decided_by: null }),
        pending_proposal: {
          version_id: "v-1",
          version: "1.0",
          proposed_by: "local:ada",
          proposed_at: "2026-11-30T10:00:00Z",
        },
      }),
      { permissions: STEWARD },
    );
    await screen.findByRole("region", { name: "Meaning" });
    expect(screen.queryByText(/waiting for review/)).toBeNull();
    // A proposal has no approver yet.
    expect(screen.queryByText("Approved by")).toBeNull();
  });

  it("warns about an overdue review and shows the overdue badge", async () => {
    renderTerm(termFixture({ review_by: "2020-01-01" }));
    expect(
      await screen.findByText("Review overdue since 1 Jan 2020"),
    ).toBeVisible();
    expect(
      screen.getByText(
        "The term stays usable. Check that it is still right, then confirm it or propose a change.",
      ),
    ).toBeVisible();
    expect(screen.getAllByText("Review overdue").length).toBeGreaterThan(0);
  });

  it("says a deprecated term keeps resolving", async () => {
    renderTerm(termFixture({ state: "deprecated" }));
    expect(await screen.findByText("This term is deprecated")).toBeVisible();
    expect(
      screen.getByText(
        "Contracts that already use it keep resolving. Do not use it for new columns.",
      ),
    ).toBeVisible();
  });
});

describe("term overview", () => {
  it("shows the meaning, synonyms, examples, technical spec and governance", async () => {
    renderTerm(termFixture());
    const meaning = await screen.findByRole("region", { name: "Meaning" });
    expect(
      within(meaning).getByText(
        "The number that identifies one customer across systems.",
      ),
    ).toBeVisible();
    expect(within(meaning).getByText("Synonyms")).toBeVisible();
    expect(within(meaning).getByText("Client")).toBeVisible();
    expect(
      within(meaning).getByText("Examples (made-up values)"),
    ).toBeVisible();
    expect(within(meaning).getByText("C-000123")).toBeVisible();

    const spec = screen.getByRole("region", { name: "Technical spec" });
    expect(
      within(spec).getByText("Logical type").nextSibling,
    ).toHaveTextContent("string");
    expect(within(spec).getByText("Format").nextSibling).toHaveTextContent(
      "uuid",
    );
    expect(
      within(spec).getByText("Allowed values").nextSibling,
    ).toHaveTextContent("AB");
    expect(within(spec).getByText("Unit").nextSibling).toHaveTextContent("EUR");

    const governance = screen.getByRole("region", { name: "Governance" });
    expect(
      within(governance).getByText("Classification").nextSibling,
    ).toHaveTextContent("InternalAnyone in the company.");
    expect(
      within(governance).getByText("Personal data (PII)").nextSibling,
    ).toHaveTextContent("Yes");
    expect(await within(governance).findByText("Ada Lovelace")).toBeVisible();
    expect(within(governance).getByText("Scope").nextSibling).toHaveTextContent(
      "acme",
    );
    expect(
      within(governance).getByText("Review by").nextSibling,
    ).toHaveTextContent("1 Dec 2099");
    expect(await within(governance).findByText("Bob Stone")).toBeVisible();
    expect(
      within(governance).getByText("Approved by").nextSibling,
    ).toHaveTextContent("Bob Stone, 30 Nov 2026");
    expect(within(governance).queryByText("Self-approved")).toBeNull();
    // No related terms: no card, and never a "None" row anywhere.
    expect(screen.queryByRole("region", { name: "Related terms" })).toBeNull();
    expect(screen.queryByText("None")).toBeNull();
  });

  it("leaves out every optional field the term does not set", async () => {
    renderTerm(
      termFixture({
        current_version: termVersionFixture({
          synonyms: [],
          examples: [],
          format: null,
          allowed_values: [],
          unit: null,
          pii: false,
        }),
      }),
    );
    const meaning = await screen.findByRole("region", { name: "Meaning" });
    expect(within(meaning).queryByText("Synonyms")).toBeNull();
    expect(within(meaning).queryByText("Examples (made-up values)")).toBeNull();
    const spec = screen.getByRole("region", { name: "Technical spec" });
    expect(within(spec).getByText("Logical type")).toBeVisible();
    for (const label of ["Format", "Allowed values", "Unit"])
      expect(within(spec).queryByText(label)).toBeNull();
    const governance = screen.getByRole("region", { name: "Governance" });
    expect(
      within(governance).getByText("Personal data (PII)").nextSibling,
    ).toHaveTextContent("No");
    expect(screen.queryByText("None")).toBeNull();
    expect(screen.queryByText("PII")).toBeNull();
  });

  it("marks a self-approved version and lists related terms with their state", async () => {
    renderTerm(
      termFixture({
        current_version: termVersionFixture({ self_approved: true }),
        related: [
          { id: "term-2", name: "Customer", state: "approved" },
          { id: "term-3", name: "Client number", state: "deprecated" },
        ],
      }),
    );
    const governance = await screen.findByRole("region", {
      name: "Governance",
    });
    expect(within(governance).getByText("Self-approved")).toBeVisible();
    const related = screen.getByRole("region", { name: "Related terms" });
    expect(
      within(related).getByRole("link", { name: "Customer" }),
    ).toHaveAttribute("href", "/glossary/terms/term-2");
    const items = within(related).getAllByRole("listitem");
    expect(within(items[0] as HTMLElement).queryByText("Approved")).toBeNull();
    expect(
      within(items[1] as HTMLElement).getByText("Deprecated"),
    ).toBeVisible();
  });
});

describe("ODCS column preview", () => {
  it("shows ODCS 3.2.0 by default, switches to 3.1.0 and copies what it shows", async () => {
    const user = userEvent.setup();
    renderTerm(termFixture());
    const card = await screen.findByRole("region", { name: "ODCS column" });
    const group = within(card).getByRole("group", { name: "ODCS version" });
    expect(
      within(group).getByRole("button", { name: "ODCS 3.2.0" }),
    ).toHaveAttribute("aria-pressed", "true");
    const yaml = () => card.querySelector("pre")?.textContent ?? "";
    expect(yaml()).toContain(
      "- name: customer_id # the contract author names the column",
    );
    expect(yaml()).toContain("enum:");
    expect(yaml()).toContain("synonym: Client");
    expect(yaml()).toContain("vendor: contractum");
    expect(yaml()).toContain(
      `url: ${window.location.origin}/api/v1/glossary/terms/term-1/versions/1`,
    );
    expect(yaml()).not.toMatch(/pii|physicalType/i);

    await user.click(within(group).getByRole("button", { name: "ODCS 3.1.0" }));
    expect(yaml()).toContain("metric: invalidValues");
    expect(yaml()).not.toContain("synonym");
    expect(yaml()).not.toContain("enum:");

    await user.click(within(card).getByRole("button", { name: "Copy YAML" }));
    expect(await navigator.clipboard.readText()).toBe(yaml());
    expect(
      within(card).getByRole("button", { name: "YAML copied" }),
    ).toBeVisible();
  });
});
