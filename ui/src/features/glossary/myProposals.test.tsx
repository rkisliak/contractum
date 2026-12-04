// My proposals through the real router: the Glossary tabs (shown by access, none with Terms
// alone), the caller's proposals newest first with the rejection reason, the row menu (Withdraw
// proposal while withdrawable, Propose again for a rejected one, no menu otherwise), the withdraw
// confirmation with its success and failure, "Propose again" pre-filling the form, and the empty
// state.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { RequestHandler } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { GlossaryMyProposalItem } from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import {
  myProposalFixture,
  termFixture,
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
const EDITOR = [...READER, "glossary:read", "glossary:propose"];
const APPROVER = [...READER, "glossary:read", "glossary:approve"];

function problem(status: number, title: string) {
  return HttpResponse.json(
    { type: "about:blank", title, status, detail: `${title}.` },
    { status, headers: { "content-type": "application/problem+json" } },
  );
}

function renderProposals({
  items = [] as GlossaryMyProposalItem[],
  permissions = EDITOR,
  path = "/glossary/proposals",
  extra = [] as RequestHandler[],
} = {}) {
  return renderApp(path, {
    folders,
    permissions,
    handlers: [
      ...extra,
      http.get("*/api/v1/glossary/my-proposals", () =>
        HttpResponse.json({ items, next_cursor: null }),
      ),
      http.get("*/api/v1/glossary/terms", () =>
        HttpResponse.json({
          items: [],
          next_cursor: null,
          letters: [],
        }),
      ),
    ],
  });
}

async function table() {
  return screen.findByRole("table", { name: "My proposals" });
}

describe("Glossary tabs", () => {
  it("shows Terms, My proposals, Review overdue and Abbreviations to a proposer", async () => {
    renderProposals();
    const tabs = await screen.findByRole("navigation", {
      name: "Glossary sections",
    });
    await waitFor(() => {
      expect(
        within(tabs)
          .getAllByRole("link")
          .map((link) => link.textContent),
      ).toEqual(["Terms", "My proposals", "Review overdue", "Abbreviations"]);
    });
    expect(
      within(tabs).getByRole("link", { name: "My proposals" }),
    ).toHaveAttribute("aria-current", "page");
    // The Terms entry of the navigation stays current on the tab.
    const nav = await screen.findByRole("navigation", { name: "Primary" });
    expect(within(nav).getByRole("link", { name: "Terms" })).toHaveAttribute(
      "aria-current",
      "page",
    );
  });

  it("shows Terms, Review overdue and Abbreviations to an approver who does not propose", async () => {
    renderProposals({ permissions: APPROVER, path: "/glossary/terms" });
    const tabs = await screen.findByRole("navigation", {
      name: "Glossary sections",
    });
    await waitFor(() => {
      expect(
        within(tabs)
          .getAllByRole("link")
          .map((link) => link.textContent),
      ).toEqual(["Terms", "Review overdue", "Abbreviations"]);
    });
  });

  it("shows a reader Terms and the read-only Abbreviations tab only", async () => {
    const { queryClient } = renderProposals({
      permissions: READER,
      path: "/glossary/terms",
    });
    const tabs = await screen.findByRole("navigation", {
      name: "Glossary sections",
    });
    // Every access answer is in, so a tab that needs more access would show by now.
    await waitFor(() => {
      expect(queryClient.isFetching()).toBe(0);
    });
    expect(
      within(tabs)
        .getAllByRole("link")
        .map((link) => link.textContent),
    ).toEqual(["Terms", "Abbreviations"]);
  });
});

describe("My proposals list", () => {
  it("lists the proposals in the server's order with their facts", async () => {
    renderProposals({
      items: [
        myProposalFixture({ version_id: "p-2", name: "Order total" }),
        myProposalFixture({
          version_id: "p-1",
          base_version: null,
          computed_change: "new",
          change_type: "new",
          term_state: "proposed",
        }),
      ],
    });
    const rows = within(await table())
      .getAllByRole("row")
      .slice(1);
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent("Order total");
    expect(rows[0]).toHaveTextContent("Change to version 1.0");
    expect(rows[0]).toHaveTextContent("Minor change");
    expect(rows[0]).toHaveTextContent("Proposed");
    expect(rows[0]).toHaveTextContent("28 Nov 2026");
    expect(rows[1]).toHaveTextContent("New term");
    // A new term carries no change badge: line 2 already says "New term".
    expect(
      within(rows[1] as HTMLElement).queryByText("Minor change"),
    ).toBeNull();
    expect(
      within(rows[0] as HTMLElement).getByRole("link", { name: "Order total" }),
    ).toHaveAttribute("href", "/glossary/terms/term-1");
  });

  it("shows the full reason under a rejected row's state", async () => {
    renderProposals({
      items: [
        myProposalFixture({
          state: "rejected",
          withdrawable: false,
          decided_by: "local:bob",
          decided_at: "2026-11-30T11:00:00Z",
          rejection_reason: "Use the CRM spelling of the name.",
        }),
      ],
    });
    const row = within(await table()).getAllByRole("row")[1] as HTMLElement;
    // The State cell, and its phone copy under the name (CSS shows one of them).
    expect(within(row).getAllByText("Rejected")).toHaveLength(2);
    expect(
      within(row).getAllByText("Reason: Use the CRM spelling of the name."),
    ).toHaveLength(2);
    // Updated is the decision date.
    expect(row).toHaveTextContent("30 Nov 2026");
  });

  it("offers only what the server allows in the row menu", async () => {
    const actor = userEvent.setup();
    renderProposals({
      items: [
        myProposalFixture({ version_id: "p-3", name: "Pending one" }),
        myProposalFixture({
          version_id: "p-2",
          name: "Rejected one",
          state: "rejected",
          withdrawable: false,
          rejection_reason: "No.",
        }),
        myProposalFixture({
          version_id: "p-1",
          name: "Approved one",
          state: "approved",
          withdrawable: false,
        }),
      ],
    });
    await table();
    expect(
      screen.queryByRole("button", { name: "Actions for Approved one" }),
    ).toBeNull();
    await actor.click(
      screen.getByRole("button", { name: "Actions for Pending one" }),
    );
    let menu = await screen.findByRole("menu");
    expect(
      within(menu)
        .getAllByRole("menuitem")
        .map((item) => item.textContent),
    ).toEqual(["Withdraw proposal"]);
    await actor.keyboard("{Escape}");
    await actor.click(
      screen.getByRole("button", { name: "Actions for Rejected one" }),
    );
    menu = await screen.findByRole("menu");
    expect(
      within(menu)
        .getAllByRole("menuitem")
        .map((item) => item.textContent),
    ).toEqual(["Propose again"]);
  });

  it("withdraws after the confirmation and refreshes the list", async () => {
    const actor = userEvent.setup();
    let withdrawn: string | null = null;
    let reads = 0;
    renderApp("/glossary/proposals", {
      folders,
      permissions: EDITOR,
      handlers: [
        http.get("*/api/v1/glossary/my-proposals", () => {
          reads += 1;
          return HttpResponse.json({
            items: [
              myProposalFixture({
                withdrawable: withdrawn === null,
                state: withdrawn === null ? "proposed" : "withdrawn",
              }),
            ],
            next_cursor: null,
          });
        }),
        http.post("*/api/v1/glossary/proposals/:id/withdraw", ({ params }) => {
          withdrawn = String(params.id);
          return HttpResponse.json(termFixture());
        }),
      ],
    });
    await table();
    await actor.click(
      screen.getByRole("button", { name: "Actions for Customer ID" }),
    );
    await actor.click(
      await screen.findByRole("menuitem", { name: "Withdraw proposal" }),
    );
    const dialog = await screen.findByRole("alertdialog", {
      name: "Withdraw the proposal for Customer ID?",
    });
    expect(dialog).toHaveTextContent(
      "It leaves the review queue. You can propose the term again later.",
    );
    expect(
      within(dialog).getByRole("button", { name: "Keep proposal" }),
    ).toHaveFocus();
    await actor.click(
      within(dialog).getByRole("button", { name: "Withdraw proposal" }),
    );
    expect(await screen.findByText("Proposal withdrawn")).toBeVisible();
    expect(withdrawn).toBe("p-1");
    await waitFor(() => {
      expect(reads).toBeGreaterThan(1);
    });
    expect(
      // The State column's badge (the phone copy under the name is hidden at this width).
      (await within(await table()).findAllByText("Withdrawn")).at(-1),
    ).toBeVisible();
  });

  it("keeps the confirmation open with the refusal when the withdrawal fails", async () => {
    const actor = userEvent.setup();
    renderProposals({
      items: [myProposalFixture()],
      extra: [
        http.post("*/api/v1/glossary/proposals/:id/withdraw", () =>
          problem(409, "Conflict"),
        ),
      ],
    });
    await table();
    await actor.click(
      screen.getByRole("button", { name: "Actions for Customer ID" }),
    );
    await actor.click(
      await screen.findByRole("menuitem", { name: "Withdraw proposal" }),
    );
    const dialog = await screen.findByRole("alertdialog");
    await actor.click(
      within(dialog).getByRole("button", { name: "Withdraw proposal" }),
    );
    expect(await within(dialog).findByText("Conflict")).toBeVisible();
    expect(screen.queryByText("Proposal withdrawn")).toBeNull();
  });

  it("shows the empty state with Propose term", async () => {
    renderProposals();
    expect(
      await screen.findByRole("heading", { name: "No proposals yet" }),
    ).toBeVisible();
    expect(
      screen.getByText(
        "Terms you propose appear here with their review status.",
      ),
    ).toBeVisible();
    expect(
      screen.getAllByRole("link", { name: "Propose term" }).length,
    ).toBeGreaterThan(1);
  });

  it("shows a failed list with Retry loading", async () => {
    renderApp("/glossary/proposals", {
      folders,
      permissions: EDITOR,
      handlers: [
        http.get("*/api/v1/glossary/my-proposals", () =>
          problem(500, "Internal Server Error"),
        ),
      ],
    });
    expect(
      await screen.findByRole("button", { name: "Retry loading" }),
    ).toBeVisible();
  });
});

describe("Propose again", () => {
  const rejectedChange = termVersionFixture({
    id: "p-9",
    state: "rejected",
    version: "1.1",
    minor: 1,
    name: "Customer ID",
    meaning: "The rejected meaning, kept for another try.",
    unit: "USD",
    related_term_ids: ["term-7", "term-hidden"],
  });

  function proposalHandlers(version = rejectedChange) {
    return [
      http.get("*/api/v1/glossary/proposals/:id", () =>
        HttpResponse.json({
          proposal: version,
          base: termVersionFixture(),
          folder_id: "acme-id",
          state: "rejected",
          computed_change: "minor",
          reason_codes: [],
          flags: { own: true, classification_lowered: false },
          near_duplicates: [],
          decision: null,
          can_approve: false,
          can_reject: false,
          approve_blocked_reason: null,
        }),
      ),
      http.get("*/api/v1/glossary/terms/:id", ({ params }) => {
        if (params.id === "term-7")
          return HttpResponse.json(
            termFixture({ id: "term-7", name: "Customer" }),
          );
        if (params.id === "term-hidden") return problem(404, "Not Found");
        return HttpResponse.json(termFixture());
      }),
      http.get("*/api/v1/glossary/similar", () =>
        HttpResponse.json({ items: [] }),
      ),
      http.post("*/api/v1/glossary/terms/:id/change-check", () =>
        HttpResponse.json({
          change: "minor",
          reason_codes: [],
          provisional_version: "1.1",
          classification_lowered: false,
        }),
      ),
    ];
  }

  it("opens the change form pre-filled with a rejected change", async () => {
    const actor = userEvent.setup();
    renderProposals({
      items: [
        myProposalFixture({
          version_id: "p-9",
          state: "rejected",
          withdrawable: false,
          rejection_reason: "No.",
        }),
      ],
      extra: proposalHandlers(),
    });
    await table();
    await actor.click(
      screen.getByRole("button", { name: "Actions for Customer ID" }),
    );
    await actor.click(
      await screen.findByRole("menuitem", { name: "Propose again" }),
    );
    expect(
      await screen.findByRole("heading", {
        level: 1,
        name: "Propose a change to Customer ID",
      }),
    ).toBeVisible();
    expect(await screen.findByRole("textbox", { name: "Meaning" })).toHaveValue(
      "The rejected meaning, kept for another try.",
    );
    expect(screen.getByRole("textbox", { name: /^Unit/ })).toHaveValue("USD");
    // The visible related term keeps its name; a hidden one is left out.
    expect(
      screen.getByRole("button", { name: "Remove Customer" }),
    ).toBeVisible();
  });

  it("opens the new-term form pre-filled with a rejected new term", async () => {
    const actor = userEvent.setup();
    const rejectedNew = termVersionFixture({
      id: "p-8",
      term_id: "term-8",
      term_state: "rejected",
      state: "rejected",
      name: "Order key",
      meaning: "A rejected new term.",
      related_term_ids: [],
    });
    renderProposals({
      items: [
        myProposalFixture({
          version_id: "p-8",
          term_id: "term-8",
          name: "Order key",
          base_version: null,
          computed_change: "new",
          change_type: "new",
          state: "rejected",
          term_state: "rejected",
          withdrawable: false,
          rejection_reason: "Too vague.",
        }),
      ],
      extra: proposalHandlers(rejectedNew),
    });
    await table();
    await actor.click(
      screen.getByRole("button", { name: "Actions for Order key" }),
    );
    await actor.click(
      await screen.findByRole("menuitem", { name: "Propose again" }),
    );
    expect(
      await screen.findByRole("heading", { level: 1, name: "Propose a term" }),
    ).toBeVisible();
    expect(await screen.findByRole("textbox", { name: "Name" })).toHaveValue(
      "Order key",
    );
    expect(screen.getByRole("textbox", { name: "Meaning" })).toHaveValue(
      "A rejected new term.",
    );
  });
});
