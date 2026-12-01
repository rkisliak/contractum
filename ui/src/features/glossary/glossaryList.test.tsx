// The Glossary through the real router: the sidebar entry, the /glossary redirect, the terms list
// (merged Term cell, State, "Load more terms", a failed later page, the search box on ?q=, the
// empty states for proposers and readers, problems), the toolbar filters on typed search params,
// the badges and responsive columns, the phone Filters drawer, and the term page (header,
// meaning, NotFound).
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type {
  GlossaryTerm,
  GlossaryTermListItem,
  GlossaryTermVersion,
} from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import { renderDataHook } from "@/test/governance-hooks";
import { http, HttpResponse, server } from "@/test/msw";
import {
  makeFolder,
  makeMe,
  renderApp,
  ROOT_ID,
  rootFolder,
} from "@/test/renderApp";
import { useTermVersion } from "./api";
import { classificationLabel, termStateLabel } from "./copy";
import {
  cleanSearch,
  filterCount,
  isFiltered,
  parseOwner,
  termListParams,
  validateGlossarySearch,
} from "./search";
import { TermBadges } from "./TermBadges";

vi.setConfig({ testTimeout: 60000 });

const TOOLBAR = "Search and filter terms";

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
const PROPOSER = [...READER, "glossary:read", "glossary:propose"];

function item(
  overrides: Partial<GlossaryTermListItem> = {},
): GlossaryTermListItem {
  return {
    id: "term-1",
    name: "Customer ID",
    meaning_preview: "The number that identifies one customer across systems.",
    logical_type: "string",
    format: null,
    classification: "internal",
    pii: true,
    state: "approved",
    review_by: "2027-12-01",
    overdue: false,
    folder_id: "acme-id",
    organization_id: "acme-id",
    matched: null,
    ...overrides,
  };
}

function version(
  overrides: Partial<GlossaryTermVersion> = {},
): GlossaryTermVersion {
  return {
    id: "v-1",
    term_id: "term-1",
    term_state: "approved",
    version: "1.0",
    major: 1,
    minor: 0,
    state: "approved",
    name: "Customer ID",
    meaning: "The number that identifies one customer across systems.",
    synonyms: ["Client"],
    examples: [],
    logical_type: "string",
    format: null,
    allowed_values: [],
    unit: null,
    classification: "internal",
    pii: true,
    owner: { type: "user", id: "local:ada" },
    related_term_ids: [],
    change_type: "breaking",
    computed_change: "breaking",
    reason_codes: [],
    content_sha256: "abc",
    proposed_by: "local:ada",
    proposed_at: "2026-11-30T10:00:00Z",
    decided_by: "local:bob",
    decided_at: "2026-11-30T11:00:00Z",
    self_approved: false,
    classification_lowered: false,
    stable_url: "/api/v1/glossary/terms/term-1/versions/1",
    ...overrides,
  };
}

function term(overrides: Partial<GlossaryTerm> = {}): GlossaryTerm {
  return {
    id: "term-1",
    folder_id: "acme-id",
    organization_id: "acme-id",
    name: "Customer ID",
    state: "approved",
    review_by: "2027-12-01",
    stable_url: "/api/v1/glossary/terms/term-1/versions/1",
    current_version: version(),
    proposal: null,
    created_by: "local:ada",
    created_at: "2026-11-30T10:00:00Z",
    updated_by: "local:bob",
    updated_at: "2026-11-30T11:00:00Z",
    ...overrides,
  };
}

const page = (items: GlossaryTermListItem[], next_cursor: string | null) =>
  HttpResponse.json({ items, next_cursor, letters: ["C"] });

const problem = (status: number, title: string) =>
  HttpResponse.json(
    { type: "urn:dc:problem:test", title, status },
    { status, headers: { "Content-Type": "application/problem+json" } },
  );

describe("Glossary navigation", () => {
  it("shows Glossary > Terms to a folder reader and marks it current on the list", async () => {
    renderApp("/glossary/terms", {
      folders,
      permissions: READER,
      handlers: [http.get("*/api/v1/glossary/terms", () => page([], null))],
    });
    const nav = await screen.findByRole("navigation", { name: "Primary" });
    const entry = await within(nav).findByRole("link", { name: "Terms" });
    expect(entry).toHaveAttribute("href", "/glossary/terms");
    expect(entry).toHaveAttribute("aria-current", "page");
    expect(within(nav).getByText("Glossary")).toBeVisible();
  });

  it("hides the entry from a principal without any folder read", async () => {
    renderApp("/", {
      folders,
      permissions: ["glossary:list"],
    });
    const nav = await screen.findByRole("navigation", { name: "Primary" });
    await within(nav).findByRole("link", { name: "Folders" });
    expect(within(nav).queryByRole("link", { name: "Terms" })).toBeNull();
  });

  it("redirects /glossary to the terms list", async () => {
    const { router } = renderApp("/glossary", {
      folders,
      permissions: READER,
      handlers: [http.get("*/api/v1/glossary/terms", () => page([], null))],
    });
    await screen.findByRole("heading", { level: 1, name: "Glossary" });
    expect(router.state.location.pathname).toBe("/glossary/terms");
  });
});

describe("terms list", () => {
  it("renders each term as a dictionary entry and pages with Load more terms", async () => {
    const user = userEvent.setup();
    const seen: Record<string, string>[] = [];
    renderApp("/glossary/terms", {
      folders,
      permissions: READER,
      handlers: [
        http.get("*/api/v1/glossary/terms", ({ request }) => {
          const params = new URL(request.url).searchParams;
          seen.push(Object.fromEntries(params.entries()));
          return params.get("cursor") === null
            ? page([item()], "c-2")
            : page(
                [
                  item({
                    id: "term-2",
                    name: "Order total",
                    meaning_preview: "",
                    state: "deprecated",
                  }),
                ],
                null,
              );
        }),
      ],
    });
    expect(
      await screen.findByRole("heading", { level: 1, name: "Glossary" }),
    ).toBeVisible();
    expect(
      screen.getByText(
        "The agreed meaning, type and classification of business terms you can see.",
      ),
    ).toBeVisible();
    const link = await screen.findByRole("link", { name: "Customer ID" });
    expect(link).toHaveAttribute("href", "/glossary/terms/term-1");
    const row = link.closest("tr") as HTMLElement;
    expect(
      within(row).getByText(
        "The number that identifies one customer across systems.",
      ),
    ).toBeVisible();
    expect(within(row).getByText("Approved")).toBeVisible();
    expect(
      screen.getByRole("columnheader", { name: "Term" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("columnheader", { name: "State" }),
    ).toBeInTheDocument();
    // No total anywhere: the footer counts only what is loaded.
    expect(screen.getByText("Showing 1 loaded")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Load more terms" }));
    const second = await screen.findByRole("link", { name: "Order total" });
    expect(
      within(second.closest("tr") as HTMLElement).getByText("Deprecated"),
    ).toBeVisible();
    // An empty meaning leaves line 2 out rather than rendering an empty paragraph.
    expect(
      (second.closest("td, th") as HTMLElement).querySelectorAll("p"),
    ).toHaveLength(0);
    expect(screen.getByText("All results loaded")).toBeVisible();
    // The first page carries only the page size, the next one the cursor (a first page may be
    // asked twice when the session settles, never with other parameters).
    expect(seen[0]).toEqual({ limit: "50" });
    expect(seen.at(-1)).toEqual({ limit: "50", cursor: "c-2" });
    expect(
      seen.every((params) => params.limit === "50" && !("q" in params)),
    ).toBe(true);
  });

  it("keeps the loaded rows when a later page fails, and retries it", async () => {
    const user = userEvent.setup();
    let failNext = true;
    renderApp("/glossary/terms", {
      folders,
      permissions: READER,
      handlers: [
        http.get("*/api/v1/glossary/terms", ({ request }) => {
          if (new URL(request.url).searchParams.get("cursor") === null)
            return page([item()], "c-2");
          if (failNext) {
            failNext = false;
            return problem(500, "Term list failed");
          }
          return page([item({ id: "term-2", name: "Order total" })], null);
        }),
      ],
    });
    await screen.findByRole("link", { name: "Customer ID" });
    await user.click(screen.getByRole("button", { name: "Load more terms" }));
    expect(await screen.findByText("Term list failed")).toBeVisible();
    expect(screen.getByRole("link", { name: "Customer ID" })).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Retry loading" }));
    expect(
      await screen.findByRole("link", { name: "Order total" }),
    ).toBeVisible();
  });

  it("shows why a search matched: a synonym or an abbreviation", async () => {
    renderApp("/glossary/terms?q=client", {
      folders,
      permissions: READER,
      handlers: [
        http.get("*/api/v1/glossary/terms", () =>
          page(
            [
              item({ matched: { kind: "synonym", value: "client" } }),
              item({
                id: "term-2",
                name: "Customer address",
                matched: { kind: "abbreviation", value: "cust" },
              }),
            ],
            null,
          ),
        ),
      ],
    });
    expect(await screen.findByText("Matched synonym “client”")).toBeVisible();
    expect(screen.getByText("Matched abbreviation “cust”")).toBeVisible();
  });

  it("binds the search box to ?q= after typing stops, and clears it from the no-match state", async () => {
    const user = userEvent.setup();
    const queries: (string | null)[] = [];
    const { router } = renderApp("/glossary/terms", {
      folders,
      permissions: READER,
      handlers: [
        http.get("*/api/v1/glossary/terms", ({ request }) => {
          const q = new URL(request.url).searchParams.get("q");
          queries.push(q);
          return q === null ? page([item()], null) : page([], null);
        }),
      ],
    });
    await screen.findByRole("link", { name: "Customer ID" });
    const box = screen.getByRole("searchbox", { name: "Search terms" });
    expect(box).toHaveAttribute("maxLength", "200");
    expect(box.closest("form")).toBe(
      screen.getByRole("search", { name: TOOLBAR }),
    );
    await user.type(box, "  zzz ");
    await waitFor(() => {
      expect(router.state.location.search).toEqual({ q: "zzz" });
    });
    expect(
      await screen.findByRole("heading", {
        name: "No terms match these filters.",
      }),
    ).toBeVisible();
    expect(
      screen.getByText(
        "Check the spelling, try a synonym, or clear the filters.",
      ),
    ).toBeVisible();
    expect(queries).toContain("zzz");
    // The toolbar and the empty state both offer it; this is the empty state's.
    const clears = screen.getAllByRole("button", { name: "Clear filters" });
    expect(clears).toHaveLength(2);
    await user.click(clears[1] as HTMLElement);
    await waitFor(() => {
      expect(router.state.location.search).toEqual({});
    });
    expect(box).toHaveValue("");
    expect(
      await screen.findByRole("link", { name: "Customer ID" }),
    ).toBeVisible();
  });

  it("submits the search at once on Enter", async () => {
    const user = userEvent.setup();
    const { router } = renderApp("/glossary/terms", {
      folders,
      permissions: READER,
      handlers: [
        http.get("*/api/v1/glossary/terms", () => page([item()], null)),
      ],
    });
    const box = await screen.findByRole("searchbox", { name: "Search terms" });
    await user.type(box, "cust{Enter}");
    expect(router.state.location.search).toEqual({ q: "cust" });
  });

  it("cuts a bookmarked ?q= to the 200-character limit and trims it", async () => {
    const seen: (string | null)[] = [];
    renderApp(`/glossary/terms?q=${"%20".repeat(3)}${"a".repeat(201)}`, {
      folders,
      permissions: READER,
      handlers: [
        http.get("*/api/v1/glossary/terms", ({ request }) => {
          seen.push(new URL(request.url).searchParams.get("q"));
          return page([item()], null);
        }),
      ],
    });
    await screen.findByRole("link", { name: "Customer ID" });
    expect(screen.getByRole("searchbox", { name: "Search terms" })).toHaveValue(
      "a".repeat(200),
    );
    expect(seen).toEqual(["a".repeat(200)]);
  });

  it("treats a blank ?q= as no search", async () => {
    const seen: (string | null)[] = [];
    renderApp("/glossary/terms?q=%20%20", {
      folders,
      permissions: READER,
      handlers: [
        http.get("*/api/v1/glossary/terms", ({ request }) => {
          seen.push(new URL(request.url).searchParams.get("q"));
          return page([item()], null);
        }),
      ],
    });
    await screen.findByRole("link", { name: "Customer ID" });
    expect(seen).toEqual([null]);
  });

  it("tells a proposer how to start an empty glossary", async () => {
    renderApp("/glossary/terms", {
      folders,
      permissions: PROPOSER,
      handlers: [http.get("*/api/v1/glossary/terms", () => page([], null))],
    });
    expect(
      await screen.findByRole("heading", { name: "No terms yet" }),
    ).toBeVisible();
    expect(
      await screen.findByText(
        "Propose the first term, or import a list from a CSV or JSON file.",
      ),
    ).toBeVisible();
  });

  it("tells a reader where approved terms come from", async () => {
    renderApp("/glossary/terms", {
      folders,
      permissions: READER,
      handlers: [http.get("*/api/v1/glossary/terms", () => page([], null))],
    });
    expect(
      await screen.findByRole("heading", { name: "No terms yet" }),
    ).toBeVisible();
    expect(
      screen.getByText(
        "Approved terms from the folders you can see appear here.",
      ),
    ).toBeVisible();
    expect(screen.queryByRole("button", { name: "Clear filters" })).toBeNull();
  });

  it("shows a skeleton while loading, then a problem with Retry loading", async () => {
    const user = userEvent.setup();
    let calls = 0;
    renderApp("/glossary/terms", {
      folders,
      permissions: READER,
      handlers: [
        http.get("*/api/v1/glossary/terms", async () => {
          calls += 1;
          if (calls === 1) {
            await new Promise((resolve) => setTimeout(resolve, 50));
            return problem(500, "Term list failed");
          }
          return page([item()], null);
        }),
      ],
    });
    expect(await screen.findByText("Loading terms")).toBeInTheDocument();
    expect(await screen.findByText("Term list failed")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Retry loading" }));
    expect(
      await screen.findByRole("link", { name: "Customer ID" }),
    ).toBeVisible();
  });
});

describe("terms toolbar and filters", () => {
  const params = (request: Request) =>
    Object.fromEntries(new URL(request.url).searchParams.entries());

  it("is one search row with the five filters, and offers a reader only the states they read", async () => {
    renderApp("/glossary/terms", {
      folders,
      permissions: READER,
      handlers: [
        http.get("*/api/v1/glossary/terms", () => page([item()], null)),
      ],
    });
    await screen.findByRole("link", { name: "Customer ID" });
    const toolbar = screen.getByRole("search", { name: TOOLBAR });
    expect(screen.getAllByRole("search", { name: TOOLBAR })).toHaveLength(1);
    expect(
      within(toolbar).getByRole("searchbox", { name: "Search terms" }),
    ).toBeVisible();
    const state = within(toolbar).getByRole("combobox", { name: "State" });
    expect(state).toHaveValue("approved");
    await waitFor(() => {
      expect(
        within(state)
          .getAllByRole("option")
          .map((option) => option.textContent),
      ).toEqual(["Approved", "Deprecated", "Any state"]);
    });
    expect(
      within(within(toolbar).getByRole("combobox", { name: "Classification" }))
        .getAllByRole("option")
        .map((option) => option.textContent),
    ).toEqual([
      "Any classification",
      "Public",
      "Internal",
      "Confidential",
      "Restricted",
    ]);
    expect(
      within(within(toolbar).getByRole("combobox", { name: "PII" }))
        .getAllByRole("option")
        .map((option) => option.textContent),
    ).toEqual(["PII or not", "PII only", "No PII"]);
    const scope = within(toolbar).getByRole("combobox", { name: "Scope" });
    await waitFor(() => {
      expect(
        within(scope)
          .getAllByRole("option")
          .map((option) => option.textContent),
      ).toEqual(["Any folder", "Company-wide", "Acme (acme)"]);
    });
    const owner = within(toolbar).getByRole("combobox", { name: "Owner" });
    expect(owner).toHaveAttribute("placeholder", "Anyone");
    // Nothing differs from the default: no Clear filters, and the phone button reads "Filters".
    expect(
      within(toolbar).queryByRole("button", { name: "Clear filters" }),
    ).toBeNull();
    expect(
      within(toolbar).getByRole("button", { name: "Filters", hidden: true }),
    ).not.toBeVisible();
  });

  it("offers a proposer every state they may read", async () => {
    renderApp("/glossary/terms", {
      folders,
      permissions: PROPOSER,
      handlers: [
        http.get("*/api/v1/glossary/terms", () => page([item()], null)),
      ],
    });
    const state = await screen.findByRole("combobox", { name: "State" });
    await waitFor(() => {
      expect(
        within(state)
          .getAllByRole("option")
          .map((option) => option.textContent),
      ).toEqual([
        "Approved",
        "Proposed",
        "Deprecated",
        "Rejected",
        "Any state",
      ]);
    });
  });

  it("writes each filter to its search param, keeps the others, and clears them all", async () => {
    const user = userEvent.setup();
    const seen: Record<string, string>[] = [];
    const { router } = renderApp("/glossary/terms?q=cust&letter=C", {
      folders,
      permissions: PROPOSER,
      handlers: [
        http.get("*/api/v1/glossary/terms", ({ request }) => {
          seen.push(params(request));
          return page([item()], null);
        }),
      ],
    });
    await screen.findByRole("link", { name: "Customer ID" });
    const toolbar = screen.getByRole("search", { name: TOOLBAR });
    await waitFor(() => {
      expect(
        within(toolbar).getAllByRole("option", { name: "Proposed" }),
      ).toHaveLength(1);
    });
    await user.selectOptions(
      within(toolbar).getByRole("combobox", { name: "State" }),
      "proposed",
    );
    await user.selectOptions(
      within(toolbar).getByRole("combobox", { name: "Classification" }),
      "confidential",
    );
    await user.selectOptions(
      within(toolbar).getByRole("combobox", { name: "PII" }),
      "no",
    );
    await waitFor(() => {
      expect(
        within(toolbar).getAllByRole("option", { name: "Acme (acme)" }),
      ).toHaveLength(1);
    });
    await user.selectOptions(
      within(toolbar).getByRole("combobox", { name: "Scope" }),
      "acme-id",
    );
    await waitFor(() => {
      expect(router.state.location.search).toEqual({
        q: "cust",
        letter: "C",
        state: "proposed",
        classification: "confidential",
        pii: "no",
        folder: "acme-id",
      });
    });
    await waitFor(() => {
      expect(seen.at(-1)).toEqual({
        limit: "50",
        q: "cust",
        letter: "C",
        state: "proposed",
        classification: "confidential",
        pii: "false",
        folder_id: "acme-id",
      });
    });
    expect(
      within(toolbar).getByRole("button", {
        name: "Filters (4)",
        hidden: true,
      }),
    ).toBeInTheDocument();
    // Back to the defaults: the select writes nothing for Approved.
    await user.selectOptions(
      within(toolbar).getByRole("combobox", { name: "State" }),
      "approved",
    );
    await waitFor(() => {
      expect(router.state.location.search.state).toBeUndefined();
    });
    await user.click(
      within(toolbar).getByRole("button", { name: "Clear filters" }),
    );
    await waitFor(() => {
      expect(router.state.location.search).toEqual({});
    });
    expect(
      within(toolbar).getByRole("searchbox", { name: "Search terms" }),
    ).toHaveValue("");
    expect(
      within(toolbar).queryByRole("button", { name: "Clear filters" }),
    ).toBeNull();
    await waitFor(() => {
      expect(seen.at(-1)).toEqual({ limit: "50" });
    });
  });

  it("restores a shared view from the URL and asks for exactly those filters", async () => {
    const seen: Record<string, string>[] = [];
    renderApp(
      "/glossary/terms?state=any&classification=restricted&pii=yes&folder=acme-id&owner=user%3Alocal%3Aada",
      {
        folders,
        permissions: PROPOSER,
        handlers: [
          http.get("*/api/v1/glossary/terms", ({ request }) => {
            seen.push(params(request));
            return page([item()], null);
          }),
          http.post("*/api/v1/identity/principals/names", () =>
            HttpResponse.json({
              items: [{ id: "local:ada", display_name: "Ada Lovelace" }],
            }),
          ),
        ],
      },
    );
    await screen.findByRole("link", { name: "Customer ID" });
    expect(seen[0]).toEqual({
      limit: "50",
      state: "any",
      classification: "restricted",
      pii: "true",
      folder_id: "acme-id",
      owner_type: "user",
      owner_id: "local:ada",
    });
    const toolbar = screen.getByRole("search", { name: TOOLBAR });
    expect(
      within(toolbar).getByRole("combobox", { name: "State" }),
    ).toHaveValue("any");
    expect(
      within(toolbar).getByRole("combobox", { name: "Classification" }),
    ).toHaveValue("restricted");
    expect(within(toolbar).getByRole("combobox", { name: "PII" })).toHaveValue(
      "yes",
    );
    await waitFor(() => {
      expect(
        within(toolbar).getByRole("combobox", { name: "Scope" }),
      ).toHaveValue("acme-id");
    });
    // The owner id reads as its display name once identity answers.
    await waitFor(() => {
      expect(
        within(toolbar).getByRole("combobox", { name: "Owner" }),
      ).toHaveValue("Ada Lovelace");
    });
    expect(
      within(toolbar).getByRole("button", {
        name: "Filters (5)",
        hidden: true,
      }),
    ).toBeInTheDocument();
  });

  it("drops invalid search params instead of sending them", async () => {
    const seen: Record<string, string>[] = [];
    renderApp(
      "/glossary/terms?state=everything&letter=ab&classification=secret&pii=maybe&folder=%2E%2E%2F&owner=nobody",
      {
        folders,
        permissions: READER,
        handlers: [
          http.get("*/api/v1/glossary/terms", ({ request }) => {
            seen.push(params(request));
            return page([item()], null);
          }),
        ],
      },
    );
    await screen.findByRole("link", { name: "Customer ID" });
    expect(seen).toEqual([{ limit: "50" }]);
    expect(screen.queryByRole("button", { name: "Clear filters" })).toBeNull();
  });

  it("filters by an owner picked from users and groups in one list", async () => {
    const user = userEvent.setup();
    const seen: Record<string, string>[] = [];
    const { router } = renderApp("/glossary/terms", {
      folders,
      permissions: READER,
      handlers: [
        http.get("*/api/v1/glossary/terms", ({ request }) => {
          seen.push(params(request));
          return page([item()], null);
        }),
        http.get("*/api/v1/identity/users", () =>
          HttpResponse.json({
            items: [
              {
                id: "u-ada",
                principal_id: "local:u-ada",
                username: "ada",
                display_name: "Ada Lovelace",
                email: null,
                is_active: true,
              },
            ],
            next_cursor: null,
          }),
        ),
        http.get("*/api/v1/identity/groups", () =>
          HttpResponse.json({
            items: [{ id: "G-1", name: "Ada fans" }],
            next_cursor: null,
          }),
        ),
      ],
    });
    await screen.findByRole("link", { name: "Customer ID" });
    const owner = within(
      screen.getByRole("search", { name: TOOLBAR }),
    ).getByRole("combobox", {
      name: "Owner",
    });
    await user.type(owner, "a");
    expect(
      await screen.findByText(
        "Type at least 2 characters: name, username, email or object ID",
      ),
    ).toBeVisible();
    await user.type(owner, "da");
    const results = await screen.findByRole("listbox", {
      name: "Owner results",
    });
    expect(
      await within(results).findByRole("option", { name: /Ada fans/ }),
    ).toBeVisible();
    await user.click(
      within(results).getByRole("option", { name: /Ada Lovelace/ }),
    );
    await waitFor(() => {
      expect(router.state.location.search).toEqual({
        owner: "user:local:u-ada",
      });
    });
    expect(owner).toHaveValue("Ada Lovelace");
    await waitFor(() => {
      expect(seen.at(-1)).toEqual({
        limit: "50",
        owner_type: "user",
        owner_id: "local:u-ada",
      });
    });
    // Clear filters empties the picker too.
    await user.click(screen.getByRole("button", { name: "Clear filters" }));
    await waitFor(() => {
      expect(router.state.location.search).toEqual({});
    });
    expect(owner).toHaveValue("");
  });

  it("lists the owners it could load and says when a directory could not be listed", async () => {
    const user = userEvent.setup();
    renderApp("/glossary/terms", {
      folders,
      permissions: READER,
      handlers: [
        http.get("*/api/v1/glossary/terms", () => page([item()], null)),
        http.get("*/api/v1/identity/groups", () => problem(403, "Forbidden")),
        http.get("*/api/v1/identity/entra/groups", () =>
          HttpResponse.json({
            items: [
              {
                id: "eg-1",
                object_id: "0f0e0d0c-0b0a-4908-8706-050403020100",
                display_name: "Data Owners",
              },
            ],
            next_cursor: null,
          }),
        ),
      ],
    });
    await screen.findByRole("link", { name: "Customer ID" });
    const owner = within(
      screen.getByRole("search", { name: TOOLBAR }),
    ).getByRole("combobox", { name: "Owner" });
    await user.type(owner, "data");
    const results = await screen.findByRole("listbox", {
      name: "Owner results",
    });
    expect(
      await within(results).findByRole("option", {
        name: /Data Owners.*Entra group · 0f0e0d0c/,
      }),
    ).toBeVisible();
    expect(
      screen.getByText("Some directories could not be listed."),
    ).toBeVisible();
  });

  it("says the owner list could not be loaded when no directory answers", async () => {
    const user = userEvent.setup();
    renderApp("/glossary/terms", {
      folders,
      me: makeMe({ global_permissions: [] }),
      permissions: READER,
      handlers: [
        http.get("*/api/v1/glossary/terms", () => page([item()], null)),
        http.get("*/api/v1/identity/groups", () => problem(403, "Forbidden")),
        http.get("*/api/v1/identity/entra/groups", () =>
          problem(403, "Forbidden"),
        ),
      ],
    });
    await screen.findByRole("link", { name: "Customer ID" });
    const owner = within(
      screen.getByRole("search", { name: TOOLBAR }),
    ).getByRole("combobox", {
      name: "Owner",
    });
    await user.type(owner, "ad");
    expect(
      await screen.findByText("The owner list could not be loaded."),
    ).toBeVisible();
  });

  it("names a company-wide term for a Team member whose folder list leaves Root out", async () => {
    const ledger = makeFolder({
      id: "ledger-id",
      slug: "ledger",
      display_name: "Ledger",
      path: "acme/payments/ledger",
    });
    renderApp("/glossary/terms", {
      folders: [ledger],
      permissions: READER,
      handlers: [
        http.get("*/api/v1/glossary/terms", () =>
          page(
            [
              item({
                id: "term-2",
                name: "Country",
                folder_id: "root-unseen",
                organization_id: null,
              }),
              item(),
            ],
            null,
          ),
        ),
      ],
    });
    const country = (
      await screen.findByRole("link", { name: "Country" })
    ).closest("tr") as HTMLElement;
    await waitFor(() => {
      expect(
        within(country).getAllByRole("cell", { hidden: true })[3],
      ).toHaveTextContent("Company-wide");
    });
    // A folder above the member's own stays unnamed (D-35).
    const customer = screen
      .getByRole("link", { name: "Customer ID" })
      .closest("tr") as HTMLElement;
    expect(
      within(customer).getAllByRole("cell", { hidden: true })[3],
    ).toHaveTextContent("Folder you cannot see");
  });

  it("renders the badges, the Type and Scope columns and the phone copy of the classification", async () => {
    renderApp("/glossary/terms", {
      folders,
      permissions: PROPOSER,
      handlers: [
        http.get("*/api/v1/glossary/terms", () =>
          page(
            [
              item({
                state: "proposed",
                classification: "confidential",
                pii: true,
                overdue: true,
                format: "uuid",
              }),
              item({
                id: "term-2",
                name: "Country",
                classification: "public",
                pii: false,
                folder_id: ROOT_ID,
                organization_id: null,
              }),
            ],
            null,
          ),
        ),
      ],
    });
    const first = (
      await screen.findByRole("link", { name: "Customer ID" })
    ).closest("tr") as HTMLElement;
    // jsdom lays out at 1024px: Type and Scope are in the table but hidden below 1280px.
    expect(
      screen
        .getAllByRole("columnheader", { hidden: true })
        .map((header) => header.textContent),
    ).toEqual(["Term", "Type", "Classification", "State", "Scope"]);
    expect(
      screen.getAllByRole("columnheader").map((header) => header.textContent),
    ).toEqual(["Term", "Classification", "State"]);
    const cells = within(first).getAllByRole("cell", { hidden: true });
    expect(cells[0]).not.toBeVisible();
    expect(cells[1]).toBeVisible();
    expect(cells[3]).not.toBeVisible();
    // Type: the logical type, then the format.
    expect(cells[0]).toHaveTextContent("string · uuid");
    // Classification column: classification then PII.
    expect(
      within(cells[1] as HTMLElement)
        .getAllByText(/./, { selector: "[data-badge] > span" })
        .map((label) => label.textContent),
    ).toEqual(["Confidential", "PII"]);
    // State column: the state, then Review overdue.
    expect(
      within(cells[2] as HTMLElement)
        .getAllByText(/./, { selector: "[data-badge] > span" })
        .map((label) => label.textContent),
    ).toEqual(["Proposed", "Review overdue"]);
    await waitFor(() => {
      expect(cells[3]).toHaveTextContent("acme");
    });
    // The Term cell repeats classification and PII for phones; hidden from 768px.
    const termCell = within(first).getByRole("rowheader");
    expect(within(termCell).getByText("Confidential")).not.toBeVisible();
    const second = screen
      .getByRole("link", { name: "Country" })
      .closest("tr") as HTMLElement;
    await waitFor(() => {
      expect(
        within(second).getAllByRole("cell", { hidden: true })[3],
      ).toHaveTextContent("Company-wide");
    });
    // No PII, not overdue: those badges are absent, and nothing says "No PII".
    expect(within(second).queryByText("PII")).toBeNull();
    expect(within(second).queryByText("Review overdue")).toBeNull();
    expect(
      screen.queryByText("No PII", { selector: "[data-badge] *" }),
    ).toBeNull();
    // Every badge carries a decorative icon next to its text.
    for (const badge of first.querySelectorAll("[data-badge]"))
      expect(badge.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
  });

  it("opens the phone Filters drawer, applies on Show results and clears from it", async () => {
    // The button shows below 768px only (jsdom lays out at 1024px, so it is reached hidden).
    const user = userEvent.setup();
    const { router } = renderApp("/glossary/terms?q=cust", {
      folders,
      permissions: READER,
      handlers: [
        http.get("*/api/v1/glossary/terms", () => page([item()], null)),
      ],
    });
    await screen.findByRole("link", { name: "Customer ID" });
    await user.click(
      screen.getByRole("button", { name: "Filters", hidden: true }),
    );
    const drawer = await screen.findByRole("dialog", { name: "Filters" });
    for (const name of ["State", "Classification", "PII", "Scope", "Owner"])
      expect(within(drawer).getByRole("combobox", { name })).toBeVisible();
    await user.selectOptions(
      within(drawer).getByRole("combobox", { name: "PII" }),
      "yes",
    );
    await user.selectOptions(
      within(drawer).getByRole("combobox", { name: "Classification" }),
      "internal",
    );
    // The Owner picker opens its list inside the drawer, above the modal layer.
    await user.type(
      within(drawer).getByRole("combobox", { name: "Owner" }),
      "a",
    );
    expect(
      await within(drawer).findByText(
        "Type at least 2 characters: name, username, email or object ID",
      ),
    ).toBeVisible();
    await user.clear(within(drawer).getByRole("combobox", { name: "Owner" }));
    // Nothing applies until Show results.
    expect(router.state.location.search).toEqual({ q: "cust" });
    await user.click(
      within(drawer).getByRole("button", { name: "Show results" }),
    );
    await waitFor(() => {
      expect(router.state.location.search).toEqual({
        q: "cust",
        pii: "yes",
        classification: "internal",
      });
    });
    expect(screen.queryByRole("dialog", { name: "Filters" })).toBeNull();
    await user.click(
      screen.getByRole("button", { name: "Filters (2)", hidden: true }),
    );
    const again = await screen.findByRole("dialog", { name: "Filters" });
    expect(within(again).getByRole("combobox", { name: "PII" })).toHaveValue(
      "yes",
    );
    await user.click(
      within(again).getByRole("button", { name: "Clear filters" }),
    );
    await waitFor(() => {
      expect(router.state.location.search).toEqual({ q: "cust" });
    });
    expect(screen.queryByRole("dialog", { name: "Filters" })).toBeNull();
  });
});

describe("TermBadges", () => {
  const labels = (container: HTMLElement) =>
    [...container.querySelectorAll("[data-badge]")].map(
      (badge) => badge.textContent,
    );

  it("keeps the fixed order and leaves out absent facts", () => {
    const { container, rerender } = render(
      <TermBadges
        overdue
        pii
        classification="internal"
        version="2.1"
        state="approved"
      />,
    );
    expect(labels(container)).toEqual([
      "Approved",
      "Version 2.1",
      "Internal",
      "PII",
      "Review overdue",
    ]);
    rerender(<TermBadges state="withdrawn" classification="public" />);
    expect(labels(container)).toEqual(["Withdrawn", "Public"]);
    rerender(<TermBadges state="under_review" classification="top_secret" />);
    expect(labels(container)).toEqual(["Under review", "Top secret"]);
    for (const icon of container.querySelectorAll("svg"))
      expect(icon).toHaveAttribute("aria-hidden", "true");
  });

  it("names every state and classification with its own badge row", () => {
    const { container } = render(
      <>
        {["approved", "proposed", "deprecated", "rejected", "withdrawn"].map(
          (state) => (
            <TermBadges key={state} state={state} />
          ),
        )}
        {["public", "internal", "confidential", "restricted"].map((level) => (
          <TermBadges key={level} classification={level} />
        ))}
      </>,
    );
    expect(labels(container)).toEqual([
      "Approved",
      "Proposed",
      "Deprecated",
      "Rejected",
      "Withdrawn",
      "Public",
      "Internal",
      "Confidential",
      "Restricted",
    ]);
    expect(classificationLabel("restricted")).toBe("Restricted");
  });
});

describe("glossary search params", () => {
  it("validates every key and maps the set ones to the list query", () => {
    const search = validateGlossarySearch({
      q: "  cust  ",
      letter: "c",
      state: "rejected",
      classification: "public",
      pii: "no",
      folder: "acme-id",
      owner: "local_group:g-1",
    });
    expect(search).toEqual({
      q: "cust",
      letter: "C",
      state: "rejected",
      classification: "public",
      pii: "no",
      folder: "acme-id",
      owner: "local_group:g-1",
    });
    expect(termListParams(search)).toEqual({
      q: "cust",
      letter: "C",
      state: "rejected",
      classification: "public",
      pii: false,
      folder_id: "acme-id",
      owner_type: "local_group",
      owner_id: "g-1",
    });
    expect(filterCount(search)).toBe(5);
    expect(isFiltered({ letter: "#" })).toBe(true);
    expect(isFiltered({})).toBe(false);
    expect(cleanSearch({ q: undefined, letter: "#" })).toEqual({
      letter: "#",
    });
  });

  it("rejects owners without a known type or an id, and ids past the limit", () => {
    expect(parseOwner(undefined)).toBeNull();
    expect(parseOwner("user")).toBeNull();
    expect(parseOwner("user:")).toBeNull();
    expect(parseOwner("robot:x")).toBeNull();
    expect(parseOwner(`user:${"x".repeat(201)}`)).toBeNull();
    expect(parseOwner("entra_group:abc")).toEqual({
      type: "entra_group",
      id: "abc",
    });
    expect(validateGlossarySearch({ letter: 1, folder: "a/b" })).toEqual({});
  });
});

describe("term page", () => {
  it("names the term under Home > Glossary and leads with its meaning", async () => {
    const user = userEvent.setup();
    const { router } = renderApp("/glossary/terms", {
      folders,
      permissions: READER,
      handlers: [
        http.get("*/api/v1/glossary/terms", () => page([item()], null)),
        http.get("*/api/v1/glossary/terms/:id", () =>
          HttpResponse.json(term()),
        ),
      ],
    });
    await user.click(await screen.findByRole("link", { name: "Customer ID" }));
    expect(
      await screen.findByRole("heading", { level: 1, name: "Customer ID" }),
    ).toBeVisible();
    expect(router.state.location.pathname).toBe("/glossary/terms/term-1");
    const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(crumbs).getByRole("link", { name: "Home" })).toHaveAttribute(
      "href",
      "/",
    );
    expect(
      within(crumbs).getByRole("link", { name: "Glossary" }),
    ).toHaveAttribute("href", "/glossary/terms");
    expect(within(crumbs).getByText("Customer ID")).toBeVisible();
    const meaning = screen.getByRole("region", { name: "Meaning" });
    expect(
      within(meaning).getByText(
        "The number that identifies one customer across systems.",
      ),
    ).toBeVisible();
    // The sidebar keeps Terms current on the term page.
    const nav = screen.getByRole("navigation", { name: "Primary" });
    expect(within(nav).getByRole("link", { name: "Terms" })).toHaveAttribute(
      "aria-current",
      "page",
    );
  });

  it("shows a pending proposal's meaning to a caller who reads proposals", async () => {
    renderApp("/glossary/terms/term-1", {
      folders,
      permissions: PROPOSER,
      handlers: [
        http.get("*/api/v1/glossary/terms/:id", () =>
          HttpResponse.json(
            term({
              state: "proposed",
              current_version: null,
              stable_url: null,
              proposal: version({
                state: "proposed",
                meaning: "Proposed meaning.",
              }),
            }),
          ),
        ),
      ],
    });
    expect(await screen.findByText("Proposed meaning.")).toBeVisible();
  });

  it("renders only the header when no version is readable", async () => {
    renderApp("/glossary/terms/term-1", {
      folders,
      permissions: READER,
      handlers: [
        http.get("*/api/v1/glossary/terms/:id", () =>
          HttpResponse.json(
            term({ state: "withdrawn", current_version: null, proposal: null }),
          ),
        ),
      ],
    });
    expect(
      await screen.findByRole("heading", { level: 1, name: "Customer ID" }),
    ).toBeVisible();
    expect(screen.queryByRole("region", { name: "Meaning" })).toBeNull();
  });

  it("renders NotFound with Back to the glossary for a hidden or unknown term", async () => {
    const user = userEvent.setup();
    const { router } = renderApp("/glossary/terms/nope", {
      folders,
      permissions: READER,
      handlers: [
        http.get("*/api/v1/glossary/terms/:id", () =>
          problem(404, "Not Found"),
        ),
        http.get("*/api/v1/glossary/terms", () => page([], null)),
      ],
    });
    expect(
      await screen.findByText(
        "This item does not exist, or you do not have access to it.",
      ),
    ).toBeVisible();
    const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(
      within(crumbs).getByRole("link", { name: "Glossary" }),
    ).toHaveAttribute("href", "/glossary/terms");
    await user.click(
      screen.getByRole("button", { name: "Back to the glossary" }),
    );
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/glossary/terms");
    });
  });

  it("shows any other failure as a problem with Retry loading", async () => {
    const user = userEvent.setup();
    let calls = 0;
    renderApp("/glossary/terms/term-1", {
      folders,
      permissions: READER,
      handlers: [
        http.get("*/api/v1/glossary/terms/:id", () => {
          calls += 1;
          return calls === 1
            ? problem(500, "Term list failed")
            : HttpResponse.json(term());
        }),
      ],
    });
    expect(await screen.findByText("Term list failed")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Retry loading" }));
    expect(
      await screen.findByRole("heading", { level: 1, name: "Customer ID" }),
    ).toBeVisible();
  });
});

describe("glossary hooks and copy", () => {
  it("reads one version by its reference, and waits without one", async () => {
    const refs: string[] = [];
    server.use(
      http.get("*/api/v1/glossary/terms/:id/versions/:ref", ({ params }) => {
        refs.push(String(params.ref));
        return HttpResponse.json(version());
      }),
    );
    const idle = await renderDataHook(() => useTermVersion("term-1", null));
    expect(idle.result.current.fetchStatus).toBe("idle");
    const { result } = await renderDataHook(() =>
      useTermVersion("term-1", "1"),
    );
    await waitFor(() => {
      expect(result.current.data?.version).toBe("1.0");
    });
    expect(refs).toEqual(["1"]);
  });

  it("names every term state, and an unknown one in sentence case", () => {
    expect(
      ["approved", "proposed", "deprecated", "rejected", "withdrawn"].map(
        termStateLabel,
      ),
    ).toEqual(["Approved", "Proposed", "Deprecated", "Rejected", "Withdrawn"]);
    expect(termStateLabel("under_review")).toBe("Under review");
  });
});
