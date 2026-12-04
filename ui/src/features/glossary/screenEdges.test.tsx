// Edge paths of the term page tabs, the review page, the impact preview, the update notices and
// the candidate meaning form: missing optional values are left out, unknown values read in words
// and a failed read is shown as a problem that can be retried.
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi, afterEach } from "vitest";
import type { GlossaryProposalDetail } from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import {
  myProposalFixture,
  overdueFixture,
  termFixture,
  termHistoryFixture,
  termUsageItemFixture,
  termVersionFixture,
  termVersionListItemFixture,
  impactContractFixture,
} from "@/test/glossary-fixtures";
import { http, HttpResponse } from "@/test/msw";
import { makeFolder, renderApp, rootFolder } from "@/test/renderApp";
import { computedChangeText, downgradeText } from "./ReviewPage";
import { waitedFor } from "./ReviewQueuePage";
import { ChangeBadge } from "./TermVersions";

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
  "glossary:propose",
  "glossary:approve",
];

const failed = () =>
  HttpResponse.json(
    { type: "about:blank", title: "Broken", status: 500 },
    { status: 500, headers: { "content-type": "application/problem+json" } },
  );
const page = (items: unknown[], next_cursor: string | null = null) =>
  HttpResponse.json({ items, next_cursor });

function detail(
  overrides: Partial<GlossaryProposalDetail> = {},
): GlossaryProposalDetail {
  return {
    proposal: termVersionFixture({
      id: "v-2",
      version: "1.0",
      state: "proposed",
      proposed_by: "local:eve",
      decided_by: null,
      decided_at: null,
    }),
    base: null,
    folder_id: "acme-id",
    state: "proposed",
    computed_change: "new",
    reason_codes: [],
    flags: { own: false, classification_lowered: false },
    near_duplicates: [],
    decision: null,
    can_approve: false,
    can_reject: false,
    approve_blocked_reason: null,
    ...overrides,
  };
}

describe("review wording", () => {
  it("names a minor change and words only what was lowered", () => {
    expect(computedChangeText(detail({ computed_change: "minor" }))).toBe(
      "Minor change",
    );
    expect(downgradeText(detail())).toBe(".");
    const base = termVersionFixture({ pii: true, classification: "internal" });
    expect(
      downgradeText(
        detail({
          base,
          proposal: termVersionFixture({
            pii: false,
            classification: "internal",
          }),
        }),
      ),
    ).toBe("PII from yes to no.");
  });

  it("reads an unreadable proposal time as no wait", () => {
    expect(waitedFor("not a date")).toBe(
      waitedFor("2026-01-01", Date.parse("2026-01-01")),
    );
  });

  it("reads an unknown change type in words", () => {
    render(<ChangeBadge change="on_hold" />);
    expect(screen.getByText("On hold")).toBeInTheDocument();
  });
});

describe("review page edges", () => {
  function renderReview(answer: () => Response) {
    renderApp("/glossary/review/v-2", {
      folders,
      permissions: STEWARD,
      handlers: [http.get("*/api/v1/glossary/proposals/:id", answer)],
    });
  }

  it("retries a proposal that failed to load", async () => {
    const user = userEvent.setup();
    let calls = 0;
    renderReview(() => {
      calls += 1;
      return calls === 1 ? failed() : HttpResponse.json(detail());
    });
    await user.click(await screen.findByRole("button", { name: /Retry/ }));
    expect(
      await screen.findByRole("region", { name: "Proposed term" }),
    ).toBeVisible();
  });

  it("leaves out every empty value of a new term and shows a decision without a reason", async () => {
    renderReview(() =>
      HttpResponse.json(
        detail({
          state: "rejected",
          decision: {
            by: "local:bob",
            at: "2026-11-30T11:00:00Z",
            reason: null,
          },
          proposal: termVersionFixture({
            state: "rejected",
            format: null,
            unit: null,
            allowed_values: [],
            synonyms: [],
            examples: [],
            pii: false,
            classification: "top_secret",
          }),
        }),
      ),
    );
    const card = await screen.findByRole("region", { name: "Proposed term" });
    for (const label of ["Format", "Unit", "Allowed values", "Synonyms"])
      expect(within(card).queryByText(label)).toBeNull();
    expect(within(card).getByText("Top secret")).toBeVisible();
    expect(within(card).getByText("No")).toBeVisible();
    expect(screen.getByText(/Rejected by/i)).toBeVisible();
    expect(screen.queryByText(/^Reason/)).toBeNull();
  });
});

describe("term page tabs", () => {
  function renderTab(
    path: string,
    extra: Parameters<typeof http.get>[1],
    url: string,
    term = termFixture(),
  ) {
    renderApp(`/glossary/terms/term-1${path}`, {
      folders,
      permissions: STEWARD,
      handlers: [
        http.get(url, extra),
        http.get("*/api/v1/glossary/terms/:id", () => HttpResponse.json(term)),
      ],
    });
  }

  it("retries a failed Where used", async () => {
    const user = userEvent.setup();
    let calls = 0;
    renderTab(
      "/usage",
      () => {
        calls += 1;
        return calls === 1
          ? failed()
          : page([termUsageItemFixture({ name: null })]);
      },
      "*/api/v1/glossary/terms/:id/usage",
    );
    await user.click(await screen.findByRole("button", { name: /Retry/ }));
    expect(await screen.findByRole("link", { name: "orders" })).toBeVisible();
  });

  it("shows a history row that has a change type but no version, and one with neither", async () => {
    renderTab(
      "/history",
      () =>
        page([
          termHistoryFixture({ version: null, change_type: "minor" }),
          termHistoryFixture({
            id: "h-2",
            version: null,
            change_type: null,
            changed_fields: [],
          }),
        ]),
      "*/api/v1/glossary/terms/:id/history",
    );
    expect(await screen.findByText("Minor change")).toBeVisible();
    expect(
      screen.queryByText(/^Version \d/, { selector: "td span" }),
    ).toBeNull();
  });

  it("keeps an unknown classification in words and an approver without a date", async () => {
    renderTab(
      "",
      () => page([]),
      "*/api/v1/glossary/unused",
      termFixture({
        review_by: null,
        current_version: termVersionFixture({
          classification: "top_secret",
          pii: false,
          decided_at: null,
        }),
      }),
    );
    expect((await screen.findAllByText("Top secret"))[0]).toBeVisible();
    expect(screen.getByText("Approved by")).toBeVisible();
  });

  it("compares nothing when both choices name one version", async () => {
    renderApp("/glossary/terms/term-1/versions?from=v-1&to=v-1", {
      folders,
      permissions: STEWARD,
      handlers: [
        http.get("*/api/v1/glossary/terms/:id/versions", () =>
          page([
            termVersionListItemFixture({
              id: "v-2",
              version: "2.0",
              decided_at: null,
              state: "proposed",
            }),
            termVersionListItemFixture(),
          ]),
        ),
        http.get("*/api/v1/glossary/terms/:id", () =>
          HttpResponse.json(termFixture({ related: undefined })),
        ),
      ],
    });
    expect(await screen.findByRole("table")).toBeVisible();
    expect(screen.getByText("Choose two different versions.")).toBeVisible();
  });
});

describe("lists", () => {
  it("shows My proposals' new term without a change badge and a company-wide scope", async () => {
    renderApp("/glossary/proposals", {
      folders,
      permissions: STEWARD,
      handlers: [
        http.get("*/api/v1/glossary/my-proposals", () =>
          page([
            myProposalFixture({
              computed_change: "new",
              base_version: null,
              change_type: "",
              folder_id: rootFolder.id,
            }),
            myProposalFixture({
              version_id: "p-2",
              change_type: "",
              computed_change: "breaking",
            }),
          ]),
        ),
      ],
    });
    const table = await screen.findByRole("table", { name: "My proposals" });
    expect(await within(table).findByText("Company-wide")).toBeVisible();
    expect(within(table).getByText("Breaking change")).toBeVisible();
  });

  it("retries Review overdue, then opens Propose change and closes the confirm dialog", async () => {
    const user = userEvent.setup();
    let calls = 0;
    const { router } = renderApp("/glossary/overdue", {
      folders,
      permissions: STEWARD,
      handlers: [
        http.get("*/api/v1/glossary/overdue", ({ request }) => {
          if (new URL(request.url).searchParams.get("limit") !== "50")
            return page([]);
          calls += 1;
          return calls === 1
            ? failed()
            : page([overdueFixture({ folder_id: rootFolder.id })]);
        }),
        http.get("*/api/v1/glossary/terms/:id", () =>
          HttpResponse.json(termFixture()),
        ),
      ],
    });
    await user.click(await screen.findByRole("button", { name: /Retry/ }));
    const table = await screen.findByRole("table");
    expect(within(table).getByText("Company-wide")).toBeVisible();
    await user.click(
      within(table).getByRole("button", { name: "Confirm still valid" }),
    );
    await screen.findByRole("dialog");
    await user.keyboard("{Escape}");
    await vi.waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    await user.click(
      within(table).getByRole("button", { name: /Customer ID/ }),
    );
    await user.click(
      await screen.findByRole("menuitem", { name: "Propose change" }),
    );
    await vi.waitFor(() => {
      expect(router.state.location.pathname).toBe(
        "/glossary/terms/term-1/edit",
      );
    });
  });
});

describe("impact preview edges", () => {
  it("names a column by its key or pointer, leaves out a missing version and reports a failed later page", async () => {
    const user = userEvent.setup();
    renderApp("/glossary/review/v-2", {
      folders,
      permissions: STEWARD,
      handlers: [
        http.get("*/api/v1/glossary/proposals/:id/impact", ({ request }) =>
          new URL(request.url).searchParams.has("cursor")
            ? failed()
            : HttpResponse.json({
                bound: [
                  impactContractFixture({
                    name: null,
                    semver: null,
                    columns: [
                      { column: null, key: "by key", major: 1, pointer: "/a" },
                      { column: null, key: null, major: 1, pointer: "/b" },
                    ],
                  }),
                ],
                new_matches: [],
                next_cursor: "c2",
              }),
        ),
        http.get("*/api/v1/glossary/proposals/:id", () =>
          HttpResponse.json(detail({ can_approve: true })),
        ),
      ],
    });
    await user.click(
      await screen.findByRole("button", { name: "Approve version" }),
    );
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText(/by key, \/b/)).toBeVisible();
    expect(within(dialog).getByRole("listitem")).toHaveTextContent(
      /^orders · by key, \/b$/,
    );
    await user.click(within(dialog).getByRole("button", { name: "Show more" }));
    expect(await within(dialog).findByText("Broken")).toBeVisible();
  });
});
