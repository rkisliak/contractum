// Home's glossary cards at their edges: each card that fails offers its own retry, a rejection
// without a reason, a queue row for a new term, closing the confirm dialog, and the Glossary
// updates card's unnamed rows, failures and the contract page notice.
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { RequestHandler } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";
import { tokenStore } from "@/auth/tokenStore";
import {
  glossaryUpdateFixture,
  noticeFixture,
  overdueFixture,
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

function renderHome(handlers: RequestHandler[]) {
  return renderApp("/", {
    folders: [rootFolder, acme],
    permissions: [
      "folder:read",
      "contract:read",
      "contract:update",
      "glossary:read",
      "glossary:propose",
      "glossary:approve",
    ],
    handlers: [
      ...handlers,
      http.get("*/api/v1/contracts/glossary-updates", () => page([])),
    ],
  });
}

const failed = () =>
  HttpResponse.json(
    { type: "about:blank", title: "Broken", status: 500 },
    { status: 500, headers: { "content-type": "application/problem+json" } },
  );

const page = (items: unknown[], next_cursor: string | null = null) =>
  HttpResponse.json({ items, next_cursor });

async function card(name: string) {
  const heading = await screen.findByRole("heading", { name });
  return within(heading.closest("section") ?? document.body);
}

describe("Home glossary cards", () => {
  it("retries each failed card on its own", async () => {
    const user = userEvent.setup();
    const asked = { notices: 0, queue: 0, overdue: 0, moved: 0 };
    const count = (key: keyof typeof asked) => () => {
      asked[key] += 1;
      return failed();
    };
    renderHome([
      http.get("*/api/v1/glossary/notices", count("notices")),
      http.get("*/api/v1/glossary/review-queue", count("queue")),
      http.get("*/api/v1/glossary/overdue", count("overdue")),
      http.get("*/api/v1/contracts/glossary-updates", count("moved")),
    ]);
    for (const [name, key] of [
      ["Updates on your proposals", "notices"],
      ["Terms waiting for your review", "queue"],
      ["Terms overdue for review", "overdue"],
      ["Glossary updates", "moved"],
    ] as const) {
      const region = await card(name);
      const before = asked[key];
      await user.click(region.getByRole("button", { name: /Retry/ }));
      await vi.waitFor(() => {
        expect(asked[key]).toBeGreaterThan(before);
      });
    }
  });

  it("words a rejection without a reason and a new term waiting, with no summary", async () => {
    renderHome([
      http.get("*/api/v1/glossary/notices", () =>
        page([noticeFixture({ outcome: "rejected", reason: null })]),
      ),
      http.get("*/api/v1/glossary/review-queue/summary", failed),
      http.get("*/api/v1/glossary/review-queue", () =>
        page([
          {
            version_id: "v-1",
            term_id: "term-1",
            name: "Order total",
            folder_id: "acme-id",
            computed_change: "new",
            proposed_at: "2026-11-01T00:00:00Z",
          },
        ]),
      ),
      http.get("*/api/v1/glossary/overdue", () => page([overdueFixture()])),
    ]);
    const updates = await card("Updates on your proposals");
    expect(updates.getByText("Customer ID 1.1 was rejected.")).toBeVisible();
    const review = await card("Terms waiting for your review");
    expect(review.getByRole("link", { name: "Order total" })).toBeVisible();
    expect(review.queryByText(/New term|change/)).toBeNull();
    expect(
      review.getByRole("link", { name: "Open review queue (1)" }),
    ).toHaveAttribute("href", "/glossary/review");
  });

  it("closes Confirm still valid without confirming", async () => {
    const user = userEvent.setup();
    renderHome([
      http.get("*/api/v1/glossary/overdue", () => page([overdueFixture()])),
    ]);
    const overdue = await card("Terms overdue for review");
    await user.click(
      overdue.getByRole("button", { name: "Confirm still valid" }),
    );
    await screen.findByRole("dialog");
    await user.keyboard("{Escape}");
    await vi.waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
  });
});

describe("Glossary updates card", () => {
  const item = {
    contract_id: "c-1",
    folder_id: "acme-id",
    name: null,
    odcs_id: "orders-odcs",
    semver: "1.0.0",
    version_id: "v-1",
    updates: [glossaryUpdateFixture({ name: null })],
  };

  it("falls back to the ODCS id, leaves an unnamed term unlinked and keeps rows when a later page fails", async () => {
    const user = userEvent.setup();
    renderHome([
      http.get("*/api/v1/contracts/glossary-updates", ({ request }) =>
        new URL(request.url).searchParams.has("cursor")
          ? failed()
          : page([item], "c2"),
      ),
    ]);
    const updates = await card("Glossary updates");
    expect(updates.getByRole("link", { name: "orders-odcs" })).toHaveAttribute(
      "href",
      "/contracts/c-1",
    );
    expect(updates.getByText(/: bound to v1, now v2/)).toBeVisible();
    expect(updates.queryByRole("link", { name: /: bound to v1/ })).toBeNull();
    await user.click(updates.getByRole("button", { name: "Load more" }));
    expect(await updates.findByText("Broken")).toBeVisible();
    expect(updates.getByRole("link", { name: "orders-odcs" })).toBeVisible();
  });
});
