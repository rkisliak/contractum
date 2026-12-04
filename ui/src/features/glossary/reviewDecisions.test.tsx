// The review decisions' edge paths: how each refusal reads (decision.tsx), reload after someone
// else decided, the review date of a leap day, field refusals beside other errors, and closing the
// dialogs without deciding.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Problem } from "@/api/problem";
import type { GlossaryProposalDetail } from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import { termFixture, termVersionFixture } from "@/test/glossary-fixtures";
import { http, HttpResponse, server } from "@/test/msw";
import { makeFolder, renderApp, rootFolder } from "@/test/renderApp";
import { inTwelveMonths } from "./ApproveDialog";
import { glossaryCopy } from "./copy";
import { refusalText } from "./decision";

const copy = glossaryCopy.review;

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

function refused(slug: string, status = 403): Problem {
  return {
    kind: "problem",
    status,
    slug,
    title: "Refused",
    detail: null,
    errors: [],
    requestId: null,
  };
}

function invalid(errors: { pointer: string; detail: string }[]) {
  return HttpResponse.json(
    {
      type: "urn:dc:problem:validation-error",
      title: "Unprocessable Content",
      status: 422,
      detail: "The request is invalid.",
      errors,
    },
    { status: 422, headers: { "Content-Type": "application/problem+json" } },
  );
}

async function openDialog(button: string) {
  await heading();
  await userEvent.click(screen.getByRole("button", { name: button }));
  return screen.findByRole("dialog");
}

async function closed() {
  await waitFor(() => {
    expect(screen.queryByRole("dialog")).toBeNull();
  });
}

describe("refusalText", () => {
  it("maps each fixed refusal and leaves every other problem as it came", () => {
    const token = refused("interactive-session-required");
    expect(refusalText(token, "approve")).toBe(copy.tokenApprove);
    expect(refusalText(token, "reject")).toBe(copy.tokenReject);
    expect(refusalText(refused("term-proposal-decided", 409), "reject")).toBe(
      copy.alreadyDecided,
    );
    expect(refusalText(refused("self-approval-refused"), "approve")).toBe(
      copy.ownBlocked,
    );
    expect(
      refusalText(refused("classification-downgrade-refused"), "approve"),
    ).toBe(copy.downgradeBlocked);
    expect(refusalText(refused("forbidden"), "approve")).toBeNull();
    expect(
      refusalText({ kind: "network", status: 0, requestId: null }, "approve"),
    ).toBeNull();
  });
});

describe("inTwelveMonths", () => {
  it("moves 29 February to 28 February", () => {
    expect(inTwelveMonths("2028-02-29")).toBe("2029-02-28");
    expect(inTwelveMonths("2028-02-28")).toBe("2029-02-28");
  });
});

describe("approve dialog edges", () => {
  const minor = () => detailFixture({ computed_change: "minor" });

  async function submit(dialog: HTMLElement) {
    await userEvent.click(
      within(dialog).getByRole("button", { name: copy.approve }),
    );
  }

  it("closes with Keep reviewing without deciding", async () => {
    const { calls } = renderReview(detailFixture());
    const dialog = await openDialog("Approve version");
    await userEvent.click(
      within(dialog).getByRole("button", { name: copy.keepReviewing }),
    );
    await closed();
    expect(calls.approve).toEqual([]);
  });

  it("sends the change type last chosen", async () => {
    const { calls } = renderReview(minor());
    const dialog = await openDialog("Approve version");
    await userEvent.click(
      within(dialog).getByRole("radio", { name: /breaking/i }),
    );
    await userEvent.click(
      within(dialog).getByRole("radio", { name: /minor/i }),
    );
    await submit(dialog);
    await closed();
    expect(calls.approve).toEqual([
      expect.objectContaining({ change_type: "minor" }),
    ]);
  });

  it.each([
    { computed: "minor" as const, version: "1.2" },
    { computed: "new" as const, version: "1.0" },
  ])(
    "names version $version when the answer holds no approved version",
    async ({ computed, version }) => {
      renderReview(
        detailFixture(
          computed === "new"
            ? { computed_change: computed, base: null }
            : { computed_change: computed },
        ),
        {
          approve: () =>
            HttpResponse.json(termFixture({ current_version: null })),
        },
      );
      const dialog = await openDialog("Approve version");
      await submit(dialog);
      expect(
        await screen.findByText(copy.approved("Customer ID", version)),
      ).toBeVisible();
    },
  );

  it("shows other errors in an alert beside a refused date", async () => {
    renderReview(minor(), {
      approve: () =>
        invalid([
          { pointer: "/body/review_by", detail: "Too far ahead." },
          { pointer: "/body/other", detail: "Unknown member." },
        ]),
    });
    const dialog = await openDialog("Approve version");
    await submit(dialog);
    expect(await within(dialog).findAllByText("Too far ahead.")).toHaveLength(
      2,
    );
    expect(within(dialog).getByText("The request is invalid.")).toBeVisible();
  });
});

describe("reject dialog edges", () => {
  async function reject(dialog: HTMLElement) {
    await userEvent.type(within(dialog).getByRole("textbox"), "Not needed");
    await userEvent.click(
      within(dialog).getByRole("button", { name: copy.reject }),
    );
  }

  it("puts a refused reason on its field without an alert", async () => {
    renderReview(detailFixture(), {
      reject: () => invalid([{ pointer: "/body/reason", detail: "Say more." }]),
    });
    const dialog = await openDialog("Reject proposal");
    await reject(dialog);
    expect(await within(dialog).findByText("Say more.")).toBeVisible();
    expect(within(dialog).queryByText("The request is invalid.")).toBeNull();
  });

  it("shows other errors in an alert beside a refused reason", async () => {
    renderReview(detailFixture(), {
      reject: () =>
        invalid([
          { pointer: "/body/reason", detail: "Say more." },
          { pointer: "/body/other", detail: "Unknown member." },
        ]),
    });
    const dialog = await openDialog("Reject proposal");
    await reject(dialog);
    expect(
      await within(dialog).findByText("The request is invalid."),
    ).toBeVisible();
  });

  it("reloads the proposal when someone else decided it first", async () => {
    let reads = 0;
    renderReview(detailFixture(), {
      reject: () => problem(409, "term-proposal-decided"),
    });
    server.use(
      http.get("*/api/v1/glossary/proposals/:id", () => {
        reads += 1;
        return HttpResponse.json(detailFixture());
      }),
    );
    const dialog = await openDialog("Reject proposal");
    await reject(dialog);
    expect(await within(dialog).findByText(copy.alreadyDecided)).toBeVisible();
    const before = reads;
    await userEvent.click(
      within(dialog).getByRole("button", { name: copy.reload }),
    );
    await closed();
    await waitFor(() => {
      expect(reads).toBeGreaterThan(before);
    });
  });
});
