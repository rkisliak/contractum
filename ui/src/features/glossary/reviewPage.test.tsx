// The review page through the real router: warnings first (self-approval, a lower
// classification), the actions the server's hints allow (disabled Approve with its reason for a
// steward on a downgrade, none on the steward's own proposal, "Approve and flag" for a Global
// admin), a decided proposal, the Changes diff or the Proposed term, the Proposal facts, Similar
// terms, and the Approve and Reject dialogs with their success and refusal paths.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { GlossaryProposalDetail } from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import { termFixture, termVersionFixture } from "@/test/glossary-fixtures";
import { http, HttpResponse } from "@/test/msw";
import { makeFolder, renderApp, rootFolder } from "@/test/renderApp";
import { inTwelveMonths } from "./ApproveDialog";
import { todayIso } from "./copy";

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

const base = termVersionFixture({
  id: "v-1",
  version: "1.1",
  major: 1,
  minor: 1,
  classification: "confidential",
  pii: true,
  unit: null,
});

function detailFixture(
  overrides: Partial<GlossaryProposalDetail> = {},
): GlossaryProposalDetail {
  return {
    proposal: termVersionFixture({
      id: "v-2",
      version: "2.0",
      major: 2,
      minor: 0,
      state: "proposed",
      unit: "EUR",
      classification: "confidential",
      pii: true,
      synonyms: ["Client", "Customer number"],
      change_type: "breaking",
      computed_change: "breaking",
      reason_codes: ["unit_changed"],
      proposed_by: "local:eve",
      proposed_at: "2026-11-28T09:00:00Z",
      decided_by: null,
      decided_at: null,
      stable_url: null,
    }),
    base,
    folder_id: "acme-id",
    state: "proposed",
    computed_change: "breaking",
    reason_codes: ["unit_changed"],
    flags: { own: false, classification_lowered: false },
    near_duplicates: [],
    decision: null,
    can_approve: true,
    can_reject: true,
    approve_blocked_reason: null,
    ...overrides,
  };
}

const NAMES: Record<string, string> = {
  "local:ada": "Ada Lovelace",
  "local:bob": "Bob Stone",
  "local:eve": "Eve Park",
};

function problem(status: number, slug: string, detail = "Refused.") {
  return HttpResponse.json(
    {
      type: `urn:dc:problem:${slug}`,
      title: "Refused",
      status,
      detail,
    },
    { status, headers: { "Content-Type": "application/problem+json" } },
  );
}

type Calls = { approve: unknown[]; reject: unknown[]; queue: number };

function renderReview(
  detail: GlossaryProposalDetail,
  {
    approve = () =>
      HttpResponse.json(
        termFixture({
          current_version: termVersionFixture({ version: "2.0" }),
        }),
      ),
    reject = () => HttpResponse.json(termFixture()),
  }: {
    approve?: () => Response;
    reject?: () => Response;
  } = {},
) {
  const calls: Calls = { approve: [], reject: [], queue: 0 };
  const rendered = renderApp("/glossary/review/v-2", {
    folders,
    permissions: STEWARD,
    handlers: [
      // The Approve dialog's impact preview (impactPreview.test.tsx covers its states).
      http.get("*/api/v1/glossary/proposals/:id/impact", () =>
        HttpResponse.json({ bound: [], new_matches: [], next_cursor: null }),
      ),
      http.get("*/api/v1/glossary/proposals/:id", () =>
        HttpResponse.json(detail),
      ),
      http.post(
        "*/api/v1/glossary/proposals/:id/approve",
        async ({ request }) => {
          calls.approve.push(await request.json());
          return approve();
        },
      ),
      http.post(
        "*/api/v1/glossary/proposals/:id/reject",
        async ({ request }) => {
          calls.reject.push(await request.json());
          return reject();
        },
      ),
      http.get("*/api/v1/glossary/review-queue", () => {
        calls.queue += 1;
        return HttpResponse.json({ items: [], next_cursor: null });
      }),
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
  return { ...rendered, calls };
}

async function heading() {
  return screen.findByRole("heading", { level: 1, name: "Review Customer ID" });
}

function headerOf(h1: HTMLElement): HTMLElement {
  const row = h1.parentElement?.parentElement;
  if (!row) throw new Error("no header row");
  return row;
}

describe("review page", () => {
  it("shows the badges, the diff against the approved version and the proposal facts", async () => {
    renderReview(detailFixture());
    const header = headerOf(await heading());
    expect(within(header).getByText("Breaking change")).toBeVisible();
    expect(within(header).getByText("Proposed")).toBeVisible();
    expect(
      within(header).getByRole("button", { name: "Approve version" }),
    ).toBeEnabled();
    expect(
      within(header).getByRole("button", { name: "Reject proposal" }),
    ).toBeEnabled();
    const changes = screen.getByRole("region", { name: "Changes" });
    expect(
      within(changes).getAllByText("Changes from 1.1 to 2.0")[0],
    ).toBeInTheDocument();
    expect(within(changes).getAllByText("Unit").length).toBeGreaterThan(0);
    const facts = screen.getByRole("region", { name: "Proposal" });
    expect(await within(facts).findByText("Eve Park")).toBeVisible();
    expect(within(facts).getByText("28 Nov 2026")).toBeVisible();
    expect(within(facts).getByText("acme")).toBeVisible();
    expect(within(facts).getByText("Breaking: the unit changed")).toBeVisible();
    // No warning applies and no similar term exists: neither is rendered.
    expect(screen.queryByText("You proposed this change")).toBeNull();
    expect(screen.queryByText("This lowers the classification")).toBeNull();
    expect(screen.queryByRole("region", { name: "Similar terms" })).toBeNull();
  });

  it("shows a new term's values instead of a diff, and its similar terms", async () => {
    renderReview(
      detailFixture({
        base: null,
        computed_change: "new",
        reason_codes: [],
        proposal: termVersionFixture({
          id: "v-2",
          version: "1.0",
          state: "proposed",
          computed_change: "new",
          proposed_by: "local:eve",
          decided_by: null,
          decided_at: null,
        }),
        near_duplicates: [
          {
            id: "term-7",
            name: "Customer number",
            folder_id: rootFolder.id,
            state: "approved",
            reason: "similar_to",
            blocking: false,
          },
        ],
      }),
    );
    await heading();
    const card = screen.getByRole("region", { name: "Proposed term" });
    expect(
      within(card).getByText(
        "The number that identifies one customer across systems.",
      ),
    ).toBeVisible();
    expect(within(card).getByText("Logical type")).toBeVisible();
    expect(within(card).getByText("Anyone in the company.")).toBeVisible();
    expect(screen.queryByRole("region", { name: "Changes" })).toBeNull();
    const facts = screen.getByRole("region", { name: "Proposal" });
    expect(within(facts).getByText("New term")).toBeVisible();
    const similar = screen.getByRole("region", { name: "Similar terms" });
    const link = within(similar).getByRole("link", { name: /Customer number/ });
    expect(link).toHaveAttribute("href", "/glossary/terms/term-7");
    expect(link).toHaveAttribute("target", "_blank");
    // Inside its card the list has no second "Similar terms already exist" title.
    expect(
      within(similar).queryByText("Similar terms already exist"),
    ).toBeNull();
  });

  it("disables Approve for a data steward on a lower classification and keeps Reject", async () => {
    const user = userEvent.setup();
    renderReview(
      detailFixture({
        proposal: termVersionFixture({
          id: "v-2",
          version: "2.0",
          major: 2,
          minor: 0,
          state: "proposed",
          classification: "internal",
          pii: false,
          proposed_by: "local:eve",
          decided_by: null,
          decided_at: null,
        }),
        flags: { own: false, classification_lowered: true },
        can_approve: false,
        can_reject: true,
        approve_blocked_reason: "downgrade",
      }),
    );
    const header = headerOf(await heading());
    expect(within(header).getByText("Classification lowered")).toBeVisible();
    const warning = screen
      .getByText("This lowers the classification")
      .closest("[role=status]");
    expect(warning).toHaveTextContent(
      "From Confidential to Internal, and PII from yes to no. Only a Global admin can approve this, and the approval is always flagged in the audit log.",
    );
    const approve = within(header).getByRole("button", {
      name: "Approve version",
    });
    expect(approve).toHaveAttribute("aria-disabled", "true");
    expect(approve).toHaveAccessibleDescription(
      "Only a Global admin can approve a lower classification.",
    );
    await user.click(approve);
    expect(screen.queryByRole("dialog")).toBeNull();
    await user.click(
      within(header).getByRole("button", { name: "Reject proposal" }),
    );
    expect(
      await screen.findByRole("dialog", { name: "Reject Customer ID 2.0" }),
    ).toBeVisible();
  });

  it("tells a data steward that another steward must approve their own proposal", async () => {
    renderReview(
      detailFixture({
        flags: { own: true, classification_lowered: false },
        can_approve: false,
        can_reject: false,
        approve_blocked_reason: "own",
      }),
    );
    const header = headerOf(await heading());
    expect(
      screen.getByText(
        "You proposed this change, so another data steward must approve it.",
      ),
    ).toBeVisible();
    expect(within(header).queryByRole("button")).toBeNull();
    expect(
      screen.queryByText("As a Global admin you can approve it."),
    ).toBeNull();
  });

  it("warns a Global admin about their own lowered proposal and flags the approval", async () => {
    const user = userEvent.setup();
    renderReview(
      detailFixture({
        proposal: termVersionFixture({
          id: "v-2",
          version: "2.0",
          major: 2,
          minor: 0,
          state: "proposed",
          classification: "internal",
          pii: true,
          proposed_by: "local:ada",
          decided_by: null,
          decided_at: null,
        }),
        flags: { own: true, classification_lowered: true },
      }),
    );
    const header = headerOf(await heading());
    expect(within(header).getByText("Your proposal")).toBeVisible();
    expect(screen.getByText("You proposed this change")).toBeVisible();
    expect(
      screen.getByText(
        "As a Global admin you can approve it. The approval is flagged in the audit log.",
      ),
    ).toBeVisible();
    expect(
      screen
        .getByText("This lowers the classification")
        .closest("[role=status]"),
    ).toHaveTextContent("From Confidential to Internal.");
    await user.click(
      within(header).getByRole("button", { name: "Approve and flag" }),
    );
    const dialog = await screen.findByRole("dialog", {
      name: "Approve Customer ID 2.0",
    });
    expect(
      within(dialog).getByText("This approval is flagged in the audit log."),
    ).toBeVisible();
    expect(
      within(dialog).getByRole("button", { name: "Approve and flag" }),
    ).toBeVisible();
  });

  it("shows who decided a decided proposal, and no actions", async () => {
    renderReview(
      detailFixture({
        state: "rejected",
        decision: {
          by: "local:bob",
          at: "2026-11-30T11:00:00Z",
          reason: "Use the existing Customer number term.",
        },
        can_approve: false,
        can_reject: false,
      }),
    );
    const header = headerOf(await heading());
    expect(within(header).getByText("Rejected")).toBeVisible();
    expect(within(header).queryByRole("button")).toBeNull();
    expect(
      await screen.findByText(
        "This proposal was rejected by Bob Stone on 30 Nov 2026.",
      ),
    ).toBeVisible();
    expect(
      screen.getByText("Reason: Use the existing Customer number term."),
    ).toBeVisible();
  });

  it("renders NotFound for a hidden or unknown proposal", async () => {
    renderApp("/glossary/review/v-404", {
      folders,
      permissions: STEWARD,
      handlers: [
        http.get("*/api/v1/glossary/proposals/:id", () =>
          problem(404, "not-found"),
        ),
      ],
    });
    expect(
      await screen.findByText(
        "This item does not exist, or you do not have access to it.",
      ),
    ).toBeVisible();
  });
});

describe("approve dialog", () => {
  it("preselects breaking, keeps minor disabled with the reason and defaults the review date", async () => {
    const user = userEvent.setup();
    renderReview(detailFixture());
    const header = headerOf(await heading());
    await user.click(
      within(header).getByRole("button", { name: "Approve version" }),
    );
    const dialog = await screen.findByRole("dialog", {
      name: "Approve Customer ID 2.0",
    });
    const group = within(dialog).getByRole("group", { name: "Change type" });
    const minor = within(group).getByRole("radio", {
      name: "Minor change (version 1.2)",
    });
    const breaking = within(group).getByRole("radio", {
      name: "Breaking change (version 2.0)",
    });
    expect(minor).toBeDisabled();
    expect(breaking).toBeChecked();
    expect(
      within(dialog).getByText(
        "The server classed this as breaking because the unit changed. You can raise a change to breaking, never lower it.",
      ),
    ).toBeVisible();
    const reviewBy = within(dialog).getByLabelText(/Review by/);
    expect(reviewBy).toHaveValue(inTwelveMonths(todayIso()));
    expect(
      within(dialog).getByText("Default: 12 months from today."),
    ).toBeVisible();
    expect(
      within(dialog).queryByText("This approval is flagged in the audit log."),
    ).toBeNull();
  });

  it("lets a minor change be raised to breaking", async () => {
    const user = userEvent.setup();
    const { calls } = renderReview(
      detailFixture({
        computed_change: "minor",
        reason_codes: ["synonyms_changed"],
        proposal: termVersionFixture({
          id: "v-2",
          version: "1.2",
          major: 1,
          minor: 2,
          state: "proposed",
          computed_change: "minor",
          proposed_by: "local:eve",
          decided_by: null,
          decided_at: null,
        }),
      }),
    );
    const header = headerOf(
      await screen.findByRole("heading", {
        level: 1,
        name: "Review Customer ID",
      }),
    );
    await user.click(
      within(header).getByRole("button", { name: "Approve version" }),
    );
    const dialog = await screen.findByRole("dialog", {
      name: "Approve Customer ID 1.2",
    });
    const minor = within(dialog).getByRole("radio", {
      name: "Minor change (version 1.2)",
    });
    expect(minor).toBeEnabled();
    expect(minor).toBeChecked();
    expect(within(dialog).queryByText(/The server classed this/)).toBeNull();
    await user.click(
      within(dialog).getByRole("radio", {
        name: "Breaking change (version 2.0)",
      }),
    );
    await user.click(
      within(dialog).getByRole("button", { name: "Approve version" }),
    );
    await waitFor(() => {
      expect(calls.approve).toHaveLength(1);
    });
    expect(calls.approve[0]).toEqual({
      change_type: "breaking",
      review_by: inTwelveMonths(todayIso()),
    });
  });

  it("approves, toasts the version and returns to the queue, refreshing it", async () => {
    const user = userEvent.setup();
    const { calls, router } = renderReview(detailFixture());
    const header = headerOf(await heading());
    await user.click(
      within(header).getByRole("button", { name: "Approve version" }),
    );
    const dialog = await screen.findByRole("dialog", {
      name: "Approve Customer ID 2.0",
    });
    await user.click(
      within(dialog).getByRole("button", { name: "Approve version" }),
    );
    expect(await screen.findByText("Customer ID 2.0 approved")).toBeVisible();
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/glossary/review");
    });
    expect(calls.approve[0]).toEqual({
      change_type: "breaking",
      review_by: inTwelveMonths(todayIso()),
    });
    await waitFor(() => {
      expect(calls.queue).toBeGreaterThan(0);
    });
    expect(await screen.findByText("Nothing to review")).toBeVisible();
  });

  it("sends no change type for a new term", async () => {
    const user = userEvent.setup();
    const { calls } = renderReview(
      detailFixture({
        base: null,
        computed_change: "new",
        reason_codes: [],
        proposal: termVersionFixture({
          id: "v-2",
          version: "1.0",
          state: "proposed",
          proposed_by: "local:eve",
          decided_by: null,
          decided_at: null,
        }),
      }),
    );
    const header = headerOf(await heading());
    await user.click(
      within(header).getByRole("button", { name: "Approve version" }),
    );
    const dialog = await screen.findByRole("dialog", {
      name: "Approve Customer ID 1.0",
    });
    expect(
      within(dialog).queryByRole("group", { name: "Change type" }),
    ).toBeNull();
    await user.click(
      within(dialog).getByRole("button", { name: "Approve version" }),
    );
    await waitFor(() => {
      expect(calls.approve).toEqual([
        { review_by: inTwelveMonths(todayIso()) },
      ]);
    });
  });

  it("asks for an interactive sign-in when a token cannot approve, and stays open", async () => {
    const user = userEvent.setup();
    renderReview(detailFixture(), {
      approve: () => problem(403, "interactive-session-required"),
    });
    const header = headerOf(await heading());
    await user.click(
      within(header).getByRole("button", { name: "Approve version" }),
    );
    const dialog = await screen.findByRole("dialog", {
      name: "Approve Customer ID 2.0",
    });
    await user.click(
      within(dialog).getByRole("button", { name: "Approve version" }),
    );
    expect(
      await within(dialog).findByText(
        "Approving needs an interactive sign-in. Access tokens and API keys cannot approve. Sign in to the web app and try again.",
      ),
    ).toBeVisible();
    expect(screen.getByRole("dialog")).toBeVisible();
  });

  it("offers Reload proposal when someone else decided first", async () => {
    const user = userEvent.setup();
    renderReview(detailFixture(), {
      approve: () => problem(409, "term-proposal-decided"),
    });
    const header = headerOf(await heading());
    await user.click(
      within(header).getByRole("button", { name: "Approve version" }),
    );
    const dialog = await screen.findByRole("dialog", {
      name: "Approve Customer ID 2.0",
    });
    await user.click(
      within(dialog).getByRole("button", { name: "Approve version" }),
    );
    expect(
      await within(dialog).findByText(
        "Someone already decided this proposal. Reload to see the result.",
      ),
    ).toBeVisible();
    await user.click(
      within(dialog).getByRole("button", { name: "Reload proposal" }),
    );
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
  });

  it("puts a refused review date on its field", async () => {
    const user = userEvent.setup();
    renderReview(detailFixture(), {
      approve: () =>
        HttpResponse.json(
          {
            type: "urn:dc:problem:validation-error",
            title: "Unprocessable Content",
            status: 422,
            errors: [
              {
                pointer: "/body/review_by",
                detail: "The review date must not be in the past.",
              },
            ],
          },
          {
            status: 422,
            headers: { "Content-Type": "application/problem+json" },
          },
        ),
    });
    const header = headerOf(await heading());
    await user.click(
      within(header).getByRole("button", { name: "Approve version" }),
    );
    const dialog = await screen.findByRole("dialog", {
      name: "Approve Customer ID 2.0",
    });
    await user.click(
      within(dialog).getByRole("button", { name: "Approve version" }),
    );
    expect(
      await within(dialog).findByText(
        "The review date must not be in the past.",
      ),
    ).toBeVisible();
  });

  it("refuses an empty or past review date before asking the server", async () => {
    const user = userEvent.setup();
    const { calls } = renderReview(detailFixture());
    const header = headerOf(await heading());
    await user.click(
      within(header).getByRole("button", { name: "Approve version" }),
    );
    const dialog = await screen.findByRole("dialog", {
      name: "Approve Customer ID 2.0",
    });
    const reviewBy = within(dialog).getByLabelText(/Review by/);
    await user.clear(reviewBy);
    await user.click(
      within(dialog).getByRole("button", { name: "Approve version" }),
    );
    expect(
      await within(dialog).findByText("Choose the next review date."),
    ).toBeVisible();
    await user.type(reviewBy, "2000-01-01");
    await user.click(
      within(dialog).getByRole("button", { name: "Approve version" }),
    );
    expect(
      await within(dialog).findByText("Choose today or a later date."),
    ).toBeVisible();
    expect(calls.approve).toHaveLength(0);
  });
});

describe("reject dialog", () => {
  it("focuses the required reason, rejects with it and returns to the queue", async () => {
    const user = userEvent.setup();
    const { calls, router } = renderReview(detailFixture());
    const header = headerOf(await heading());
    await user.click(
      within(header).getByRole("button", { name: "Reject proposal" }),
    );
    const dialog = await screen.findByRole("dialog", {
      name: "Reject Customer ID 2.0",
    });
    const reason = within(dialog).getByLabelText(/Reason/);
    await waitFor(() => {
      expect(reason).toHaveFocus();
    });
    expect(reason).toHaveAttribute("maxlength", "1000");
    expect(
      within(dialog).getByText(
        "The proposer sees this. Say what to change so they can propose again.",
      ),
    ).toBeVisible();
    await user.click(
      within(dialog).getByRole("button", { name: "Reject proposal" }),
    );
    expect(
      await within(dialog).findByText("Say why you reject this proposal."),
    ).toBeVisible();
    expect(calls.reject).toHaveLength(0);
    await user.type(reason, "Use the existing Customer number term.");
    await user.click(
      within(dialog).getByRole("button", { name: "Reject proposal" }),
    );
    expect(await screen.findByText("Proposal rejected")).toBeVisible();
    expect(calls.reject).toEqual([
      { reason: "Use the existing Customer number term." },
    ]);
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/glossary/review");
    });
  });

  it("keeps the proposal open on Keep proposal open", async () => {
    const user = userEvent.setup();
    const { calls } = renderReview(detailFixture());
    const header = headerOf(await heading());
    await user.click(
      within(header).getByRole("button", { name: "Reject proposal" }),
    );
    const dialog = await screen.findByRole("dialog", {
      name: "Reject Customer ID 2.0",
    });
    await user.click(
      within(dialog).getByRole("button", { name: "Keep proposal open" }),
    );
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    expect(calls.reject).toHaveLength(0);
  });

  it("names the token refusal for a rejection", async () => {
    const user = userEvent.setup();
    renderReview(detailFixture(), {
      reject: () => problem(403, "interactive-session-required"),
    });
    const header = headerOf(await heading());
    await user.click(
      within(header).getByRole("button", { name: "Reject proposal" }),
    );
    const dialog = await screen.findByRole("dialog", {
      name: "Reject Customer ID 2.0",
    });
    await user.type(within(dialog).getByLabelText(/Reason/), "Not needed.");
    await user.click(
      within(dialog).getByRole("button", { name: "Reject proposal" }),
    );
    expect(
      await within(dialog).findByText(
        /^Rejecting needs an interactive sign-in/,
      ),
    ).toBeVisible();
  });
});
