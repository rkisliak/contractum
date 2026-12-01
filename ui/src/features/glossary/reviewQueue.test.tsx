// The Review queue through the real router: the navigation entry for approvers with its count
// pill (none at 0, "99+" above 99, named "Review queue, 3 waiting"), the rail dot, the summary's
// refresh settings, and the queue table (columns, flags, the phone badges, the empty state).
import { screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { GlossaryReviewQueueItem } from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import { http, HttpResponse } from "@/test/msw";
import { makeFolder, renderApp, rootFolder } from "@/test/renderApp";
import { glossaryKeys, REVIEW_SUMMARY_REFRESH_MS } from "./api";
import { waitedFor } from "./ReviewQueuePage";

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
const EDITOR = ["folder:read", "glossary:read-approved", "glossary:propose"];

function item(
  overrides: Partial<GlossaryReviewQueueItem> = {},
): GlossaryReviewQueueItem {
  return {
    version_id: "v-2",
    term_id: "term-1",
    name: "Customer ID",
    version: "2.0",
    base_version: "1.1",
    computed_change: "breaking",
    flags: { own: false, classification_lowered: false },
    folder_id: "acme-id",
    proposed_by: "local:eve",
    proposed_at: "2026-11-28T09:00:00Z",
    ...overrides,
  };
}

function renderQueue({
  pending = 0,
  items = [] as GlossaryReviewQueueItem[],
  permissions = STEWARD,
  path = "/glossary/review",
} = {}) {
  return renderApp(path, {
    folders,
    permissions,
    handlers: [
      http.get("*/api/v1/glossary/review-queue/summary", () =>
        HttpResponse.json({ pending }),
      ),
      http.get("*/api/v1/glossary/review-queue", () =>
        HttpResponse.json({ items, next_cursor: null }),
      ),
      http.post("*/api/v1/identity/principals/names", () =>
        HttpResponse.json({
          items: [{ id: "local:eve", display_name: "Eve Park" }],
        }),
      ),
    ],
  });
}

async function primaryNav() {
  return screen.findByRole("navigation", { name: "Primary" });
}

describe("Review queue navigation", () => {
  it("shows no pill when nothing waits", async () => {
    renderQueue({ pending: 0 });
    const nav = await primaryNav();
    const link = await within(nav).findByRole("link", { name: "Review queue" });
    expect(link).toHaveAttribute("href", "/glossary/review");
    expect(link).toHaveAttribute("aria-current", "page");
    expect(within(link).queryByText("0")).toBeNull();
  });

  it("counts the waiting proposals and says so in the link's name", async () => {
    renderQueue({ pending: 3 });
    const nav = await primaryNav();
    const link = await within(nav).findByRole("link", {
      name: "Review queue, 3 waiting",
    });
    expect(within(link).getByText("3")).toBeVisible();
  });

  it("caps the pill at 99+", async () => {
    renderQueue({ pending: 100 });
    const nav = await primaryNav();
    const link = await within(nav).findByRole("link", {
      name: "Review queue, 99+ waiting",
    });
    expect(within(link).getByText("99+")).toBeVisible();
  });

  it("marks the Glossary section on the rail with a dot and the count", async () => {
    renderQueue({ pending: 3 });
    const rail = await screen.findByRole("navigation", { name: "Sections" });
    const glossary = await within(rail).findByRole("link", {
      name: "Glossary. Review queue, 3 waiting",
    });
    expect(glossary.querySelector("span[aria-hidden='true']")).not.toBeNull();
  });

  it("names the rail section plainly when nothing waits", async () => {
    renderQueue({ pending: 0 });
    const rail = await screen.findByRole("navigation", { name: "Sections" });
    const glossary = await within(rail).findByRole("link", {
      name: "Glossary",
    });
    expect(glossary.querySelector("span")).toBeNull();
  });

  it("asks for the count every 60 seconds and when the window regains focus", async () => {
    const { queryClient } = renderQueue({ pending: 3 });
    await within(await primaryNav()).findByRole("link", {
      name: "Review queue, 3 waiting",
    });
    const query = queryClient
      .getQueryCache()
      .find({ queryKey: glossaryKeys.reviewSummary });
    expect(REVIEW_SUMMARY_REFRESH_MS).toBe(60_000);
    const options = query?.options as
      { refetchInterval?: unknown; refetchOnWindowFocus?: unknown } | undefined;
    expect(options?.refetchInterval).toBe(60_000);
    expect(options?.refetchOnWindowFocus).toBe(true);
  });

  it("is not offered to an editor, who is never asked for the count", async () => {
    let asked = false;
    renderApp("/glossary/terms", {
      folders,
      permissions: EDITOR,
      handlers: [
        http.get("*/api/v1/glossary/review-queue/summary", () => {
          asked = true;
          return HttpResponse.json({ pending: 0 });
        }),
        http.get("*/api/v1/glossary/terms", () =>
          HttpResponse.json({ items: [], next_cursor: null, letters: [] }),
        ),
      ],
    });
    const nav = await primaryNav();
    await within(nav).findByRole("link", { name: "Terms" });
    expect(
      within(nav).queryByRole("link", { name: /Review queue/ }),
    ).toBeNull();
    expect(asked).toBe(false);
  });
});

describe("Review queue page", () => {
  it("lists each proposal with its change, flags, scope, proposer and wait", async () => {
    renderQueue({
      pending: 2,
      items: [
        item(),
        item({
          version_id: "v-9",
          term_id: "term-9",
          name: "Order total",
          base_version: null,
          version: "1.0",
          computed_change: "new",
          flags: { own: true, classification_lowered: true },
          folder_id: rootFolder.id,
        }),
      ],
    });
    expect(
      await screen.findByRole("heading", { level: 1, name: "Review queue" }),
    ).toBeVisible();
    expect(
      screen.getByText(
        "Proposals you can approve. Your own proposals appear only if you are a Global admin.",
      ),
    ).toBeVisible();
    const table = await screen.findByRole("table");
    expect(
      within(table)
        .getAllByRole("columnheader")
        .map((cell) => cell.textContent),
    ).toEqual([
      "Proposal",
      "Change",
      "Flags",
      "Scope",
      "Proposed by",
      "Waiting since",
    ]);
    const [, first, second] = within(table).getAllByRole("row");
    if (!first || !second) throw new Error("rows missing");
    expect(
      within(first).getByRole("link", { name: "Customer ID" }),
    ).toHaveAttribute("href", "/glossary/review/v-2");
    expect(within(first).getByText("Change to version 1.1")).toBeVisible();
    const firstCells = within(first).getAllByRole("cell");
    expect(firstCells[0]).toHaveTextContent("Breaking change");
    // The Flags cell of a proposal without flags holds no text at all.
    expect(firstCells[1]?.textContent).toBe("");
    expect(firstCells[2]).toHaveTextContent("acme");
    expect(await within(first).findByText("Eve Park")).toBeVisible();
    const wait = firstCells.at(-1);
    expect(wait?.querySelector("[title]")).not.toBeNull();

    expect(within(second).getByText("New term")).toBeVisible();
    const secondCells = within(second).getAllByRole("cell");
    // A new term carries no change badge: line 2 says it.
    expect(secondCells[0]?.textContent).toBe("");
    expect(secondCells[1]).toHaveTextContent(
      "Your proposalClassification lowered",
    );
    expect(secondCells[2]).toHaveTextContent("Company-wide");
    // Phones keep Proposal and Waiting since: the badges repeat inside the Proposal cell.
    const header = within(second).getByRole("rowheader");
    expect(header).toHaveTextContent("New term");
    expect(header).toHaveTextContent("Your proposal");
  });

  it("says when nothing waits", async () => {
    renderQueue({ items: [] });
    expect(await screen.findByText("Nothing to review")).toBeVisible();
    expect(
      screen.getByText(
        "Proposals in your folders appear here when someone submits one.",
      ),
    ).toBeVisible();
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("shows the problem with a retry when the queue cannot load", async () => {
    renderApp("/glossary/review", {
      folders,
      permissions: STEWARD,
      handlers: [
        http.get("*/api/v1/glossary/review-queue", () =>
          HttpResponse.json(
            { type: "about:blank", title: "Service Unavailable", status: 503 },
            {
              status: 503,
              headers: { "Content-Type": "application/problem+json" },
            },
          ),
        ),
      ],
    });
    await waitFor(() => {
      expect(
        screen.getByRole("button", { name: "Retry loading" }),
      ).toBeVisible();
    });
  });
});

describe("waiting time", () => {
  const now = Date.parse("2026-12-01T12:00:00Z");
  it.each([
    ["2026-12-01T11:59:40Z", "1 minute"],
    ["2026-12-01T11:30:00Z", "30 minutes"],
    ["2026-12-01T11:00:00Z", "1 hour"],
    ["2026-12-01T02:00:00Z", "10 hours"],
    ["2026-11-30T12:00:00Z", "1 day"],
    ["2026-11-28T09:00:00Z", "3 days"],
  ])("%s reads %s", (at, text) => {
    expect(waitedFor(at, now)).toBe(text);
  });
});
