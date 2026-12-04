// The term page through the real router: the header facts and badges, the notices that apply,
// the Overview cards (with every empty optional field left out), the ODCS column preview and the
// tab navigation, and the History tab for holders of glossary:read.
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { GlossaryTerm } from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import {
  termFixture,
  termHistoryFixture,
  termVersionFixture,
} from "@/test/glossary-fixtures";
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

  it("names a company-wide term for a reader who cannot see Root", async () => {
    renderApp("/glossary/terms/term-1", {
      folders: [acme],
      permissions: READER,
      handlers: [
        http.get("*/api/v1/glossary/terms/:id", () =>
          HttpResponse.json(
            termFixture({
              folder_id: "root-unseen",
              organization_id: null,
              review_by: null,
            }),
          ),
        ),
        http.post("*/api/v1/identity/principals/names", () =>
          HttpResponse.json({
            items: [{ id: "local:ada", display_name: NAMES["local:ada"] }],
          }),
        ),
      ],
    });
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
    // An approver opens the proposal on its review page.
    expect(
      await screen.findByRole("link", { name: "Open proposal" }),
    ).toHaveAttribute("href", "/glossary/review/v-2");
  });

  it("opens a waiting change in the Versions comparison for a non-approver", async () => {
    renderTerm(
      termFixture({
        pending_proposal: {
          version_id: "v-2",
          version: "1.1",
          proposed_by: "local:eve",
          proposed_at: "2026-12-01T09:00:00Z",
        },
      }),
      { permissions: [...READER, "glossary:read", "glossary:propose"] },
    );
    const link = await screen.findByRole("link", { name: "Open proposal" });
    expect(link.getAttribute("href")).toMatch(
      /^\/glossary\/terms\/term-1\/versions\?from=v-1&to=v-2$/,
    );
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

  it("reads the cards in the phone order, which is also the focus order", async () => {
    renderTerm(
      termFixture({
        related: [{ id: "term-2", name: "Customer", state: "approved" }],
      }),
    );
    await screen.findByRole("region", { name: "Related terms" });
    const titles = screen
      .getAllByRole("heading", { level: 2 })
      .map((heading) => heading.textContent);
    expect(titles).toEqual([
      "Meaning",
      "Technical spec",
      "Governance",
      "Related terms",
      "ODCS column",
    ]);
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
    const copied = await navigator.clipboard.readText();
    // One block per YAML line: the copied text is the shown lines with their line breaks.
    expect(
      copied
        .split("\n")
        .map((line) => line.trimStart())
        .join(""),
    ).toBe(yaml());
    expect(copied).toContain("    - metric: invalidValues\n");
    expect(
      within(card).getByRole("button", { name: "YAML copied" }),
    ).toBeVisible();
  });
});

describe("term history", () => {
  const events = [
    termHistoryFixture({
      id: "h-3",
      occurred_at: "2026-12-01T12:00:00Z",
      action: "glossary_term.version_approved",
      actor: { type: "user", id: "local:ada" },
      version: "1.1",
      change_type: "minor",
      changed_fields: ["synonyms", "owner_id"],
      self_approved: true,
      review_by: "2027-12-01",
    }),
    termHistoryFixture({
      id: "h-2",
      occurred_at: "2026-12-01T10:00:00Z",
      action: "glossary_term.version_proposed",
      actor: { type: "user", id: "local:eve" },
      version: "1.1",
      version_state: "proposed",
      change_type: "breaking",
      classification_lowered: true,
      // A proposal leaves the review date alone: the date it carries is not shown.
      review_by: "2027-12-01",
    }),
    termHistoryFixture({
      id: "h-1",
      action: "glossary_term.deprecated",
      version: null,
      change_type: null,
      review_by: null,
      replaced_by_term_id: "term-7",
    }),
  ];

  function renderHistory(permissions: string[], path: string) {
    const requests: string[] = [];
    const view = renderApp(path, {
      folders,
      permissions,
      handlers: [
        http.get("*/api/v1/glossary/terms/:id", () =>
          HttpResponse.json(termFixture()),
        ),
        http.get("*/api/v1/glossary/terms/:id/history", ({ request }) => {
          requests.push(request.url);
          // A key outside the allow-list (and a planted example value) never reaches the screen.
          return HttpResponse.json({
            items: events.map((event) => ({
              ...event,
              examples: ["REAL-CUSTOMER-42"],
            })),
            next_cursor: null,
          });
        }),
        http.post("*/api/v1/identity/principals/names", () =>
          HttpResponse.json({
            items: [
              { id: "local:ada", display_name: "Ada Lovelace" },
              { id: "local:eve", display_name: "Eve Park" },
              { id: "local:bob", display_name: "Bob Stone" },
            ],
          }),
        ),
      ],
    });
    return { ...view, requests };
  }

  it("hides the History tab from a reader and never asks for the history", async () => {
    const { requests } = renderHistory(READER, "/glossary/terms/term-1");
    await heading();
    const tabs = screen.getByRole("navigation", { name: "Term sections" });
    await screen.findByRole("region", { name: "Meaning" });
    expect(within(tabs).queryByRole("link", { name: "History" })).toBeNull();
    expect(requests).toEqual([]);
  });

  it("never asks for capabilities in a folder above the caller's reach", async () => {
    const asked: (string | null)[] = [];
    renderApp("/glossary/terms/term-1/history", {
      // The term sits at Acme, which this caller cannot see (it reads approved terms from below).
      folders: [rootFolder],
      permissions: STEWARD,
      handlers: [
        http.get("*/api/v1/glossary/terms/:id", () =>
          HttpResponse.json(termFixture()),
        ),
        http.get("*/api/v1/identity/me/capabilities", ({ request }) => {
          asked.push(new URL(request.url).searchParams.get("folder_id"));
          return HttpResponse.json({
            folder_id: null,
            roles: [],
            permissions: STEWARD,
            inheritance_blocked: false,
            grantable_roles: [],
          });
        }),
      ],
    });
    expect(
      await screen.findByText("Not available at your access level"),
    ).toBeVisible();
    const tabs = screen.getByRole("navigation", { name: "Term sections" });
    expect(within(tabs).queryByRole("link", { name: "History" })).toBeNull();
    expect(asked).not.toContain("acme-id");
  });

  it("shows NotAvailable on a direct link for a reader", async () => {
    const { requests } = renderHistory(
      READER,
      "/glossary/terms/term-1/history",
    );
    expect(
      await screen.findByText("Not available at your access level"),
    ).toBeVisible();
    expect(requests).toEqual([]);
  });

  it("lists who did what, newest first, with flags and allow-listed details only", async () => {
    const user = userEvent.setup();
    const { router } = renderHistory(STEWARD, "/glossary/terms/term-1");
    await heading();
    const tabs = screen.getByRole("navigation", { name: "Term sections" });
    await user.click(
      await within(tabs).findByRole("link", { name: "History" }),
    );
    expect(router.state.location.pathname).toBe(
      "/glossary/terms/term-1/history",
    );
    const table = await screen.findByRole("table", { name: "History" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(
      rows.map((row) => within(row).getByRole("rowheader").textContent),
    ).toEqual(["Version approved", "Change proposed", "Term deprecated"]);
    const [approved, proposed, deprecated] = rows;
    if (!approved || !proposed || !deprecated) throw new Error("rows missing");
    expect(await within(approved).findByText("Ada Lovelace")).toBeVisible();
    expect(within(approved).getByText("Version 1.1")).toBeVisible();
    expect(within(approved).getByText("Minor change")).toBeVisible();
    expect(
      within(approved).getByText("Changed: Synonyms, Owner"),
    ).toBeVisible();
    expect(within(approved).getByText("Self-approved")).toBeVisible();
    expect(within(approved).getByText("Review by 1 Dec 2027")).toBeVisible();
    expect(within(proposed).getByText("Breaking change")).toBeVisible();
    expect(within(proposed).getByText("Classification lowered")).toBeVisible();
    expect(within(proposed).queryByText("Self-approved")).toBeNull();
    expect(within(proposed).queryByText(/Review by/)).toBeNull();
    expect(
      within(deprecated).getByRole("link", { name: "Open the replacing term" }),
    ).toHaveAttribute("href", "/glossary/terms/term-7");
    expect(screen.queryByText(/REAL-CUSTOMER-42/)).toBeNull();
  });

  it("shows a failed history as a problem with Retry loading", async () => {
    const user = userEvent.setup();
    let calls = 0;
    renderApp("/glossary/terms/term-1/history", {
      folders,
      permissions: STEWARD,
      handlers: [
        http.get("*/api/v1/glossary/terms/:id", () =>
          HttpResponse.json(termFixture()),
        ),
        http.get("*/api/v1/glossary/terms/:id/history", () => {
          calls += 1;
          return calls === 1
            ? HttpResponse.json(
                {
                  type: "urn:dc:problem:test",
                  title: "History failed",
                  status: 500,
                },
                {
                  status: 500,
                  headers: { "Content-Type": "application/problem+json" },
                },
              )
            : HttpResponse.json({ items: [], next_cursor: null });
        }),
      ],
    });
    expect(await screen.findByText("History failed")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Retry loading" }));
    expect(await screen.findByText("No history yet")).toBeVisible();
  });
});
