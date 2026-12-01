// The Glossary through the real router: the sidebar entry, the /glossary redirect, the terms list
// (merged Term cell, State, "Load more terms", a failed later page, the search box on ?q=, the
// empty states for proposers and readers, problems) and the term page (header, meaning, NotFound).
import { screen, waitFor, within } from "@testing-library/react";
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
import { makeFolder, renderApp, rootFolder } from "@/test/renderApp";
import { useTermVersion } from "./api";
import { termStateLabel } from "./copy";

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
    expect(box.closest("form")).toHaveAttribute("role", "search");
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
    await user.click(screen.getByRole("button", { name: "Clear filters" }));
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
