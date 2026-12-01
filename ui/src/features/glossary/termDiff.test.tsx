// TermDiff (changed fields only, Added and Removed in words, the phone blocks) and the Versions tab
// through the real router (columns, badges, reasons, "Based on", the compare bar on ?from=&to=).
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { GlossaryTermVersionListItem } from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import {
  termFixture,
  termVersionFixture,
  termVersionListItemFixture,
} from "@/test/glossary-fixtures";
import { http, HttpResponse, server } from "@/test/msw";
import { makeFolder, renderApp, rootFolder } from "@/test/renderApp";
import { changedFields, TermDiff } from "./TermDiff";
import { versionName } from "./TermVersions";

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
const STEWARD = [
  "folder:read",
  "glossary:read-approved",
  "glossary:read",
  "glossary:approve",
];

const v10 = termVersionFixture();
const v11 = termVersionFixture({
  id: "v-2",
  version: "1.1",
  minor: 1,
  synonyms: ["Customer number", "Client"],
  format: null,
  pii: false,
  meaning: "The number that names one customer.",
});

describe("changedFields", () => {
  it("lists only the changed fields, in form order, comparing lists as sets", () => {
    expect(changedFields(v10, v11)).toEqual([
      "meaning",
      "synonyms",
      "format",
      "pii",
    ]);
    expect(
      changedFields(v10, termVersionFixture({ allowed_values: ["B", "A"] })),
    ).toEqual([]);
    expect(
      changedFields(
        v10,
        termVersionFixture({ owner: { type: "local_group", id: "g-1" } }),
      ),
    ).toEqual(["owner"]);
  });
});

describe("TermDiff", () => {
  it("shows the changed fields with both meanings and Added or Removed values", async () => {
    renderApp("/glossary/terms/term-1/versions?from=v-1&to=v-2", {
      folders,
      permissions: STEWARD,
      handlers: [
        http.get("*/api/v1/glossary/terms/:id", () =>
          HttpResponse.json(termFixture()),
        ),
        http.get("*/api/v1/glossary/terms/:id/versions", () =>
          HttpResponse.json({
            items: [
              termVersionListItemFixture({
                ...v11,
                change_type: "minor",
                examples: [],
              }),
              termVersionListItemFixture(),
            ],
            next_cursor: null,
          }),
        ),
      ],
    });
    const table = await screen.findByRole("table", {
      name: "Changes from 1.0 to 1.1",
    });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows.map((row) => row.querySelector("th")?.textContent)).toEqual([
      "Meaning",
      "Synonyms",
      "Examples",
      "Format",
      "Personal data (PII)",
    ]);
    const [meaning, synonyms, examples, format, pii] = rows;
    const cells = (row: HTMLElement | undefined) =>
      row ? within(row).getAllByRole("cell") : [];
    expect(cells(meaning)[0]).toHaveTextContent(
      "The number that identifies one customer across systems.",
    );
    expect(cells(meaning)[1]).toHaveTextContent(
      "The number that names one customer.",
    );
    // "Customer number" is new in 1.1; "Client" is in both, so it carries no marker.
    expect(cells(synonyms)[0]).toHaveTextContent(/^Client$/);
    expect(cells(synonyms)[1]).toHaveTextContent("Customer numberAddedClient");
    expect(cells(examples)[0]).toHaveTextContent("C-000123Removed");
    expect(cells(examples)[1]).toHaveTextContent("Not set");
    expect(cells(format)[0]).toHaveTextContent("uuid");
    expect(cells(format)[1]).toHaveTextContent("Not set");
    expect(cells(pii)[0]).toHaveTextContent("Yes");
    expect(cells(pii)[1]).toHaveTextContent("No");
    // The phone blocks exist but are not shown at this width.
    const before = screen.getAllByText("Before (1.0)", { exact: false })[0];
    expect(before).not.toBeVisible();
  });

  it("says when two versions have the same content", () => {
    // No changed field: no table, no names to look up, so no router is needed.
    render(<TermDiff from={v10} to={v10} fromLabel="1.0" toLabel="1.0" />);
    expect(
      screen.getByText("These versions have the same content."),
    ).toBeVisible();
  });

  it("names related terms from the page, fetches others and hides unknown ones", async () => {
    server.use(
      http.get("*/api/v1/glossary/terms/:id", ({ params }) =>
        params.id === "term-9"
          ? HttpResponse.json(termFixture({ id: "term-9", name: "Account" }))
          : HttpResponse.json(
              {
                type: "urn:dc:problem:not-found",
                title: "Not Found",
                status: 404,
              },
              {
                status: 404,
                headers: { "Content-Type": "application/problem+json" },
              },
            ),
      ),
    );
    renderApp("/glossary/terms/term-1/versions?from=v-1&to=v-2", {
      folders,
      permissions: STEWARD,
      handlers: [
        http.get("*/api/v1/glossary/terms/term-1", () =>
          HttpResponse.json(
            termFixture({
              related: [{ id: "term-2", name: "Customer", state: "approved" }],
            }),
          ),
        ),
        http.get("*/api/v1/glossary/terms/:id/versions", () =>
          HttpResponse.json({
            items: [
              termVersionListItemFixture({
                id: "v-2",
                version: "1.1",
                related_term_ids: ["term-2", "term-9", "term-x"],
              }),
              termVersionListItemFixture({ related_term_ids: ["term-2"] }),
            ],
            next_cursor: null,
          }),
        ),
      ],
    });
    const table = await screen.findByRole("table", {
      name: "Changes from 1.0 to 1.1",
    });
    const row = within(table).getByRole("row", { name: /Related terms/ });
    const after = within(row).getAllByRole("cell")[1] as HTMLElement;
    expect(within(after).getByText("Customer")).toBeVisible();
    expect(await within(after).findByText("Account")).toBeVisible();
    expect(await within(after).findByText("Term not available")).toBeVisible();
    expect(within(after).getAllByText("Added")).toHaveLength(2);
  });
});

describe("versionName", () => {
  const rows: GlossaryTermVersionListItem[] = [
    termVersionListItemFixture({
      id: "v-4",
      version: "2.0",
      state: "proposed",
    }),
    termVersionListItemFixture({
      id: "v-3",
      version: "1.2",
      state: "rejected",
    }),
    termVersionListItemFixture({
      id: "v-2",
      version: "1.1",
      state: "approved",
    }),
    termVersionListItemFixture({
      id: "v-1",
      version: "1.0",
      state: "superseded",
    }),
  ];

  it("names released and proposed versions by number and the others by their base", () => {
    expect(rows.map((row) => versionName(row, rows, false))).toEqual([
      "2.0",
      "Based on 1.1",
      "1.1",
      "1.0",
    ]);
  });

  it("names a first proposal, and a base further down an unfinished list", () => {
    const first = [termVersionListItemFixture({ state: "withdrawn" })];
    expect(
      versionName(first[0] as GlossaryTermVersionListItem, first, false),
    ).toBe("First proposal");
    expect(
      versionName(first[0] as GlossaryTermVersionListItem, first, true),
    ).toBe("Based on an earlier version");
  });
});

describe("Versions tab", () => {
  const items = [
    termVersionListItemFixture({
      id: "v-3",
      version: "1.2",
      minor: 2,
      state: "rejected",
      change_type: "breaking",
      classification: "public",
      classification_lowered: true,
      decided_by: "local:bob",
      decision_reason: "Public is too open for a customer number.",
    }),
    termVersionListItemFixture({
      id: "v-2",
      version: "1.1",
      minor: 1,
      state: "approved",
      change_type: "minor",
      synonyms: ["Client", "Customer number"],
      self_approved: true,
      decided_by: "local:ada",
    }),
    termVersionListItemFixture({ state: "superseded" }),
  ];

  function renderVersions(path: string, rows = items) {
    return renderApp(path, {
      folders,
      permissions: STEWARD,
      handlers: [
        http.get("*/api/v1/glossary/terms/:id", () =>
          HttpResponse.json(termFixture()),
        ),
        http.get("*/api/v1/glossary/terms/:id/versions", () =>
          HttpResponse.json({ items: rows, next_cursor: null }),
        ),
      ],
    });
  }

  it("lists versions with change, state, decision flags and the rejection reason", async () => {
    renderVersions("/glossary/terms/term-1/versions");
    const table = await screen.findByRole("table", { name: "Versions" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(3);
    const [rejected, minor, first] = rows;
    if (!rejected || !minor || !first) throw new Error("rows missing");
    expect(within(rejected).getByRole("rowheader")).toHaveTextContent(
      "Based on 1.1Reason: Public is too open for a customer number.",
    );
    // At this width the Change and Decided by columns show each badge once; the phone copy in
    // the Version cell is hidden.
    const shownOnce = (row: HTMLElement, text: string) => {
      const visible = within(row)
        .getAllByText(text)
        .filter((node) => getComputedStyle(node).display !== "none")
        .filter((node) => !node.closest("[class*=phoneOnly]"));
      expect(visible, text).toHaveLength(1);
    };
    shownOnce(rejected, "Breaking change");
    shownOnce(rejected, "Rejected");
    shownOnce(rejected, "Classification lowered");
    expect(
      within(minor).getByRole("rowheader").querySelector("span > span"),
    ).toHaveTextContent(/^1\.1$/);
    shownOnce(minor, "Minor change");
    shownOnce(minor, "Self-approved");
    shownOnce(first, "New term");
    shownOnce(first, "Superseded");
    expect(within(first).queryByText("Self-approved")).toBeNull();
    // The phone copy exists and stays hidden at this width.
    const phone = within(minor)
      .getAllByText("Minor change")
      .find((node) => node.closest("[class*=phoneOnly]"));
    expect(phone).toBeDefined();
    expect(phone).not.toBeVisible();
  });

  it("leaves out the compare bar with one version", async () => {
    renderVersions("/glossary/terms/term-1/versions", [
      termVersionListItemFixture(),
    ]);
    await screen.findByRole("table", { name: "Versions" });
    expect(
      screen.queryByRole("form", { name: "Compare two versions" }),
    ).toBeNull();
    expect(
      screen.queryByRole("button", { name: "Compare versions" }),
    ).toBeNull();
  });

  it("compares the two newest by default and writes the choice to the URL", async () => {
    const user = userEvent.setup();
    const { router } = renderVersions("/glossary/terms/term-1/versions");
    const bar = await screen.findByRole("form", {
      name: "Compare two versions",
    });
    expect(within(bar).getByLabelText("From")).toHaveValue("v-2");
    expect(within(bar).getByLabelText("To")).toHaveValue("v-3");
    expect(screen.queryByRole("table", { name: /Changes from/ })).toBeNull();
    await user.selectOptions(within(bar).getByLabelText("From"), "v-1");
    await user.selectOptions(within(bar).getByLabelText("To"), "v-2");
    await user.click(
      within(bar).getByRole("button", { name: "Compare versions" }),
    );
    await waitFor(() => {
      expect(router.state.location.search).toEqual({ from: "v-1", to: "v-2" });
    });
    const diff = await screen.findByRole("table", {
      name: "Changes from 1.0 to 1.1",
    });
    expect(within(diff).getByText("Customer number")).toBeVisible();
    expect(within(diff).getByText("Added")).toBeVisible();
  });

  it("restores a comparison from a shared link", async () => {
    renderVersions("/glossary/terms/term-1/versions?from=v-1&to=v-3");
    expect(
      await screen.findByRole("table", {
        name: "Changes from 1.0 to Based on 1.1",
      }),
    ).toBeVisible();
    const bar = screen.getByRole("form", { name: "Compare two versions" });
    expect(within(bar).getByLabelText("From")).toHaveValue("v-1");
    expect(within(bar).getByLabelText("To")).toHaveValue("v-3");
  });

  it("asks for two different versions", async () => {
    renderVersions("/glossary/terms/term-1/versions?from=v-1&to=v-1");
    expect(
      await screen.findByText("Choose two different versions."),
    ).toBeVisible();
  });

  it("shows a failed list as a problem with Retry loading", async () => {
    const user = userEvent.setup();
    let calls = 0;
    renderApp("/glossary/terms/term-1/versions", {
      folders,
      permissions: STEWARD,
      handlers: [
        http.get("*/api/v1/glossary/terms/:id", () =>
          HttpResponse.json(termFixture()),
        ),
        http.get("*/api/v1/glossary/terms/:id/versions", () => {
          calls += 1;
          return calls === 1
            ? HttpResponse.json(
                {
                  type: "urn:dc:problem:test",
                  title: "Versions failed",
                  status: 500,
                },
                {
                  status: 500,
                  headers: { "Content-Type": "application/problem+json" },
                },
              )
            : HttpResponse.json({ items, next_cursor: null });
        }),
      ],
    });
    expect(await screen.findByText("Versions failed")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Retry loading" }));
    expect(
      await screen.findByRole("table", { name: "Versions" }),
    ).toBeVisible();
  });

  it("opens a waiting change from the term page as a comparison for a non-approver", async () => {
    const user = userEvent.setup();
    const { router } = renderApp("/glossary/terms/term-1", {
      folders,
      // Proposal readers who cannot approve (an editor's glossary:read); approvers open the
      // review page instead (termPage.test.tsx).
      permissions: STEWARD.filter(
        (permission) => permission !== "glossary:approve",
      ),
      handlers: [
        http.get("*/api/v1/glossary/terms/:id", () =>
          HttpResponse.json(
            termFixture({
              pending_proposal: {
                version_id: "v-2",
                version: "1.1",
                proposed_by: "local:eve",
                proposed_at: "2026-12-01T09:00:00Z",
              },
            }),
          ),
        ),
        http.get("*/api/v1/glossary/terms/:id/versions", () =>
          HttpResponse.json({
            items: [
              termVersionListItemFixture({
                ...v11,
                state: "proposed",
                decided_by: null,
                decided_at: null,
              }),
              termVersionListItemFixture(),
            ],
            next_cursor: null,
          }),
        ),
      ],
    });
    await user.click(
      await screen.findByRole("link", { name: "Open proposal" }),
    );
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(
        "/glossary/terms/term-1/versions",
      );
    });
    expect(router.state.location.search).toEqual({ from: "v-1", to: "v-2" });
    expect(
      await screen.findByRole("table", { name: "Changes from 1.0 to 1.1" }),
    ).toBeVisible();
  });
});
