// Review overdue through the real router: the rows most overdue first with "{n} days overdue", the
// Confirm still valid dialog (no new version, the next review date, success and failure), the row
// menu with Propose change only where the caller may propose, and the empty state.
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { RequestHandler } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { GlossaryOverdueItem } from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import { overdueFixture, termFixture } from "@/test/glossary-fixtures";
import { http, HttpResponse } from "@/test/msw";
import { makeFolder, makeMe, renderApp, rootFolder } from "@/test/renderApp";
import { inTwelveMonths } from "./ApproveDialog";
import { formatDay, todayIso } from "./copy";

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
  slug: "ledger",
  display_name: "Ledger",
  path: "acme/ledger",
  parent_id: "acme-id",
  kind: "team",
});
const folders = [rootFolder, acme, ledger];
const EDITOR = [
  "folder:read",
  "glossary:read-approved",
  "glossary:read",
  "glossary:propose",
];

function problem(status: number, title: string) {
  return HttpResponse.json(
    { type: "about:blank", title, status, detail: `${title}.` },
    { status, headers: { "content-type": "application/problem+json" } },
  );
}

function renderOverdue({
  items = [] as GlossaryOverdueItem[],
  extra = [] as RequestHandler[],
  me = makeMe(),
} = {}) {
  return renderApp("/glossary/overdue", {
    me,
    folders,
    permissions: EDITOR,
    handlers: [
      ...extra,
      http.get("*/api/v1/glossary/overdue", () =>
        HttpResponse.json({ items, next_cursor: null }),
      ),
      http.post("*/api/v1/identity/principals/names", () =>
        HttpResponse.json({
          items: [{ id: "local:ada", display_name: "Ada Lovelace" }],
        }),
      ),
    ],
  });
}

async function table() {
  return screen.findByRole("table", { name: "Terms overdue for review" });
}

describe("Review overdue list", () => {
  it("shows the description and the rows with their days overdue", async () => {
    renderOverdue({
      items: [
        overdueFixture({
          term_id: "t-2",
          name: "Order total",
          days_overdue: 40,
        }),
        overdueFixture({ days_overdue: 1, review_by: "2026-11-30" }),
      ],
    });
    expect(
      await screen.findByText(
        "Terms you own or steward whose review date has passed. They stay usable.",
      ),
    ).toBeVisible();
    const rows = within(await table())
      .getAllByRole("row")
      .slice(1);
    expect(rows[0]).toHaveTextContent("Order total");
    expect(rows[0]).toHaveTextContent("40 days overdue");
    expect(rows[1]).toHaveTextContent("30 Nov 2026");
    expect(rows[1]).toHaveTextContent("1 day overdue");
    expect(
      await within(rows[1] as HTMLElement).findByText("Ada Lovelace"),
    ).toBeVisible();
    expect(rows[1]).toHaveTextContent("acme");
    const tabs = screen.getByRole("navigation", { name: "Glossary sections" });
    expect(
      within(tabs).getByRole("link", { name: "Review overdue" }),
    ).toHaveAttribute("aria-current", "page");
  });

  it("confirms a term still valid without a new version", async () => {
    const actor = userEvent.setup();
    let confirmed: string | null = null;
    renderOverdue({
      items: [overdueFixture()],
      extra: [
        http.post("*/api/v1/glossary/terms/:id/confirm", ({ params }) => {
          confirmed = String(params.id);
          return HttpResponse.json(termFixture({ review_by: "2027-12-01" }));
        }),
      ],
    });
    await table();
    await actor.click(
      screen.getByRole("button", { name: "Confirm still valid" }),
    );
    const dialog = await screen.findByRole("dialog", {
      name: "Confirm Customer ID is still valid?",
    });
    expect(dialog).toHaveTextContent(
      `No new version is created. The next review date becomes ${formatDay(inTwelveMonths(todayIso()))}.`,
    );
    expect(
      within(dialog).getByRole("button", { name: "Keep current date" }),
    ).toBeVisible();
    await actor.click(
      within(dialog).getByRole("button", { name: "Confirm still valid" }),
    );
    expect(
      await screen.findByText(
        "Review date for Customer ID moved to 1 Dec 2027",
      ),
    ).toBeVisible();
    expect(confirmed).toBe("term-1");
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("keeps the dialog open with the refusal when the confirm fails", async () => {
    const actor = userEvent.setup();
    renderOverdue({
      items: [overdueFixture()],
      extra: [
        http.post("*/api/v1/glossary/terms/:id/confirm", () =>
          problem(409, "Conflict"),
        ),
      ],
    });
    await table();
    await actor.click(
      screen.getByRole("button", { name: "Confirm still valid" }),
    );
    const dialog = await screen.findByRole("dialog");
    await actor.click(
      within(dialog).getByRole("button", { name: "Confirm still valid" }),
    );
    expect(await within(dialog).findByText("Conflict")).toBeVisible();
    await actor.click(
      within(dialog).getByRole("button", { name: "Keep current date" }),
    );
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("offers Propose change where the caller may propose", async () => {
    const actor = userEvent.setup();
    renderOverdue({ items: [overdueFixture()] });
    await table();
    await actor.click(
      screen.getByRole("button", { name: "Actions for Customer ID" }),
    );
    expect(
      await screen.findByRole("menuitem", { name: "Propose change" }),
    ).toBeVisible();
  });

  it("leaves the menu out where the caller may not propose", async () => {
    // A Ledger editor sees an Acme term it stewards nowhere and owns: no form would accept it.
    const editor = makeMe({
      global_permissions: [],
      assignments: [
        {
          grant_id: "g",
          folder_id: "ledger-id",
          folder_path: "acme/ledger",
          role: "team_editor",
          via_group_id: null,
        },
      ],
    });
    renderOverdue({ items: [overdueFixture()], me: editor });
    await table();
    expect(
      screen.getByRole("button", { name: "Confirm still valid" }),
    ).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Actions for Customer ID" }),
    ).toBeNull();
  });

  it("shows the empty state", async () => {
    renderOverdue();
    expect(
      await screen.findByRole("heading", { name: "No terms overdue" }),
    ).toBeVisible();
    // The empty state says whose terms appear here; the tab description is left out.
    expect(
      screen.queryByText(
        "Terms you own or steward whose review date has passed. They stay usable.",
      ),
    ).toBeNull();
    expect(
      screen.getByText(
        "Terms you own or steward appear here when their review date passes.",
      ),
    ).toBeVisible();
  });
});
