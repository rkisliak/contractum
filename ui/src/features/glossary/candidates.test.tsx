// The candidates queue through the real router: the nav entry for curators only, the request
// filters from the URL, Show more without any count, the empty and no-match states, the problem
// alert that keeps the filters usable, and labels rendered as plain text.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { GlossaryCandidateItem } from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import { http, HttpResponse } from "@/test/msw";
import { makeFolder, renderApp, rootFolder } from "@/test/renderApp";
import {
  MAX_CANDIDATE_SEARCH,
  validateCandidateSearch,
} from "./CandidatesPage";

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
const CURATOR = [
  "folder:read",
  "glossary:read-approved",
  "glossary:read",
  "glossary:curate",
];
const READER = ["folder:read", "glossary:read-approved"];

function item(
  overrides: Partial<GlossaryCandidateItem> = {},
): GlossaryCandidateItem {
  return {
    id: "c-1",
    label: "customer_id",
    logical_type: "string",
    partition_folder_id: "acme-id",
    sample_keys: [
      "customer id",
      "cust id",
      "customerid",
      "client id",
      "cid",
      "c id",
    ],
    state: "open",
    ...overrides,
  };
}

type Page = { items: GlossaryCandidateItem[]; next_cursor: string | null };

function renderCandidates({
  pages = [{ items: [item()], next_cursor: null }] as Page[],
  permissions = CURATOR,
  path = "/glossary/candidates",
  status = 200,
} = {}) {
  const requests: URL[] = [];
  const view = renderApp(path, {
    folders,
    permissions,
    handlers: [
      http.get("*/api/v1/glossary/review-queue/summary", () =>
        HttpResponse.json({ pending: 0 }),
      ),
      http.get("*/api/v1/glossary/candidates", ({ request }) => {
        const url = new URL(request.url);
        requests.push(url);
        if (status !== 200)
          return HttpResponse.json(
            {
              type: "urn:dc:problem:service-unavailable",
              title: "Service unavailable",
              status,
              detail: "Identity did not answer.",
            },
            {
              status,
              headers: { "content-type": "application/problem+json" },
            },
          );
        const cursor = url.searchParams.get("cursor");
        const index = cursor === null ? 0 : Number(cursor);
        return HttpResponse.json(
          pages[index] ?? { items: [], next_cursor: null },
        );
      }),
    ],
  });
  return { ...view, requests };
}

async function primaryNav() {
  return screen.findByRole("navigation", { name: "Primary" });
}

describe("Candidates navigation", () => {
  it("shows Candidates to a curator, current on the queue", async () => {
    renderCandidates();
    const nav = await primaryNav();
    const link = await within(nav).findByRole("link", { name: "Candidates" });
    expect(link).toHaveAttribute("href", "/glossary/candidates");
    expect(link).toHaveAttribute("aria-current", "page");
  });

  it("hides Candidates without glossary:curate", async () => {
    renderCandidates({ permissions: READER });
    const nav = await primaryNav();
    await within(nav).findByRole("link", { name: "Terms" });
    await screen.findByRole("table", { name: "Candidate terms" });
    expect(
      within(nav).queryByRole("link", { name: "Candidates" }),
    ).not.toBeInTheDocument();
  });
});

describe("Candidates queue", () => {
  it("lists label, inferred type, up to five sample keys and the state", async () => {
    const { requests } = renderCandidates();
    const table = await screen.findByRole("table", { name: "Candidate terms" });
    const link = within(table).getByRole("link", { name: "customer_id" });
    expect(link).toHaveAttribute("href", "/glossary/candidates/c-1");
    const row = link.closest("tr");
    if (row === null) throw new Error("no row");
    expect(within(row).getAllByText("string").length).toBeGreaterThan(0);
    expect(within(row).getByText("client id")).toBeInTheDocument();
    expect(within(row).getByText("cid")).toBeInTheDocument();
    expect(within(row).queryByText("c id")).not.toBeInTheDocument();
    expect(within(row).getAllByText("Open").length).toBeGreaterThan(0);
    expect(requests[0]?.searchParams.get("state")).toBe("open");
    expect(requests[0]?.searchParams.has("q")).toBe(false);
    expect(requests[0]?.searchParams.has("cursor")).toBe(false);
  });

  it("sends the state and the search text from the URL", async () => {
    const { requests } = renderCandidates({
      path: "/glossary/candidates?state=dismissed&q=cust",
      pages: [{ items: [item({ state: "dismissed" })], next_cursor: null }],
    });
    await screen.findByRole("table", { name: "Candidate terms" });
    expect(requests[0]?.searchParams.get("state")).toBe("dismissed");
    expect(requests[0]?.searchParams.get("q")).toBe("cust");
    expect(screen.getByRole("button", { name: "Dismissed" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("switches the state with one tab row", async () => {
    const user = userEvent.setup();
    const { requests } = renderCandidates();
    await screen.findByRole("table", { name: "Candidate terms" });
    const group = screen.getByRole("group", { name: "State" });
    await user.click(within(group).getByRole("button", { name: "Promoted" }));
    await waitFor(() => {
      expect(requests.at(-1)?.searchParams.get("state")).toBe("promoted");
    });
  });

  it("appends the next page with Show more and never renders a count", async () => {
    const user = userEvent.setup();
    const { requests } = renderCandidates({
      pages: [
        { items: [item()], next_cursor: "1" },
        {
          items: [
            item({ id: "c-2", label: "order_total", logical_type: null }),
          ],
          next_cursor: null,
        },
      ],
    });
    await screen.findByRole("link", { name: "customer_id" });
    await user.click(
      screen.getByRole("button", { name: "Show more candidates" }),
    );
    expect(
      await screen.findByRole("link", { name: "order_total" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "customer_id" }),
    ).toBeInTheDocument();
    expect(requests.at(-1)?.searchParams.get("cursor")).toBe("1");
    expect(screen.getAllByText("Not set").length).toBeGreaterThan(0);
    expect(
      screen.queryByRole("button", { name: "Show more candidates" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText(/\b\d+ (candidates|results|total)\b/i),
    ).toBeNull();
  });

  it("shows one empty-state sentence for the state, not a filler row", async () => {
    renderCandidates({ pages: [{ items: [], next_cursor: null }] });
    expect(
      await screen.findByRole("heading", { name: "No open candidates" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("offers Clear search when a search matches nothing", async () => {
    const user = userEvent.setup();
    const { requests } = renderCandidates({
      path: "/glossary/candidates?q=zzz",
      pages: [{ items: [], next_cursor: null }],
    });
    expect(
      await screen.findByRole("heading", { name: "No candidates match “zzz”" }),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Clear search" }));
    await waitFor(() => {
      expect(requests.at(-1)?.searchParams.has("q")).toBe(false);
    });
  });

  it("renders a problem and keeps the filters usable on a 503", async () => {
    renderCandidates({ status: 503 });
    expect(
      await screen.findByRole("button", { name: "Retry loading" }),
    ).toBeVisible();
    const group = screen.getByRole("group", { name: "State" });
    expect(within(group).getByRole("button", { name: "Merged" })).toBeEnabled();
    expect(
      screen.getByRole("searchbox", { name: "Search candidates" }),
    ).toBeEnabled();
  });

  it("renders a label holding markup as literal text", async () => {
    renderCandidates({
      pages: [
        {
          items: [item({ label: '<img src=x onerror="alert(1)">' })],
          next_cursor: null,
        },
      ],
    });
    const link = await screen.findByRole("link", {
      name: '<img src=x onerror="alert(1)">',
    });
    expect(link.querySelector("img")).toBeNull();
    expect(document.querySelector("img[src='x']")).toBeNull();
  });
});

describe("validateCandidateSearch", () => {
  it("drops an unknown state and Open, and trims and cuts the search text", () => {
    expect(validateCandidateSearch({ state: "open", q: "  " })).toEqual({
      state: undefined,
      q: undefined,
    });
    expect(validateCandidateSearch({ state: "bogus" })).toEqual({
      state: undefined,
      q: undefined,
    });
    expect(validateCandidateSearch({ state: "merged", q: " cust " })).toEqual({
      state: "merged",
      q: "cust",
    });
    expect(
      validateCandidateSearch({ q: "x".repeat(MAX_CANDIDATE_SEARCH + 10) }).q,
    ).toHaveLength(MAX_CANDIDATE_SEARCH);
  });
});

describe("Candidates queue controls", () => {
  it("searches at once on Enter and returns to Open from another state", async () => {
    const user = userEvent.setup();
    const { requests, router } = renderCandidates({
      path: "/glossary/candidates?state=merged",
      pages: [
        {
          items: [item({ sample_keys: [], logical_type: null })],
          next_cursor: null,
        },
      ],
    });
    const table = await screen.findByRole("table", { name: "Candidate terms" });
    expect(within(table).queryByText("customer id")).toBeNull();
    await user.type(
      screen.getByRole("searchbox", { name: "Search candidates" }),
      "cust{Enter}",
    );
    await waitFor(() => {
      expect(requests.at(-1)?.searchParams.get("q")).toBe("cust");
    });
    await user.click(
      within(screen.getByRole("group", { name: "State" })).getByRole("button", {
        name: "Open",
      }),
    );
    await waitFor(() => {
      expect(requests.at(-1)?.searchParams.get("state")).toBe("open");
    });
    expect(router.state.location.search).not.toHaveProperty("state");
    expect(router.state.location.search).toMatchObject({ q: "cust" });
    await user.clear(
      screen.getByRole("searchbox", { name: "Search candidates" }),
    );
    await user.keyboard("{Enter}");
    await waitFor(() => {
      expect(router.state.location.search).not.toHaveProperty("q");
    });
  });

  it("retries a failed list", async () => {
    const user = userEvent.setup();
    const { requests } = renderCandidates({ status: 503 });
    await user.click(
      await screen.findByRole("button", { name: "Retry loading" }),
    );
    await waitFor(() => {
      expect(requests).toHaveLength(2);
    });
  });
});

describe("Candidates search delay", () => {
  it("searches by itself shortly after the last key", async () => {
    const { requests } = renderCandidates();
    await screen.findByRole("table", { name: "Candidate terms" });
    await userEvent.type(
      screen.getByRole("searchbox", { name: "Search candidates" }),
      "cust",
    );
    await waitFor(() => {
      expect(requests.at(-1)?.searchParams.get("q")).toBe("cust");
    });
    expect(requests.filter((url) => url.searchParams.has("q"))).toHaveLength(1);
  });
});
