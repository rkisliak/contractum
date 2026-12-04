// The impact preview in the Approve dialog: loaded when the dialog opens, the two labelled lists
// with "Show more", the empty sentence, Approve usable while the preview loads or fails, and a
// refusal in a ProblemAlert inside the dialog.
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { delay, type HttpResponseResolver } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { GlossaryProposalDetail } from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import {
  impactContractFixture,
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

const detail: GlossaryProposalDetail = {
  proposal: termVersionFixture({
    id: "v-2",
    version: "2.0",
    major: 2,
    minor: 0,
    state: "proposed",
    change_type: "breaking",
    computed_change: "breaking",
    reason_codes: ["unit_changed"],
    proposed_by: "local:eve",
    proposed_at: "2026-11-28T09:00:00Z",
    decided_by: null,
    decided_at: null,
    stable_url: null,
  }),
  base: termVersionFixture({ id: "v-1", version: "1.1", major: 1, minor: 1 }),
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
};

function renderDialog(
  impact: HttpResponseResolver,
  extra: NonNullable<
    NonNullable<Parameters<typeof renderApp>[1]>["handlers"]
  > = [],
) {
  renderApp("/glossary/review/v-2", {
    folders: [rootFolder, acme],
    permissions: [
      "folder:read",
      "glossary:read-approved",
      "glossary:read",
      "glossary:approve",
    ],
    handlers: [
      http.get("*/api/v1/glossary/proposals/:id/impact", impact),
      http.get("*/api/v1/glossary/proposals/:id", () =>
        HttpResponse.json(detail),
      ),
      ...extra,
    ],
  });
}

async function openApprove() {
  const user = userEvent.setup();
  await user.click(
    await screen.findByRole("button", { name: "Approve version" }),
  );
  return screen.findByRole("dialog", { name: /^Approve / });
}

describe("impact preview", () => {
  it("lists bound contracts and new matches, and shows more by cursor", async () => {
    const user = userEvent.setup();
    renderDialog(({ request }) => {
      const cursor = new URL(request.url).searchParams.get("cursor");
      return HttpResponse.json(
        cursor === null
          ? {
              bound: [impactContractFixture()],
              new_matches: [
                impactContractFixture({
                  contract_id: "contract-2",
                  version_id: "version-2",
                  name: "Invoices",
                  columns: [
                    {
                      column: "client_no",
                      key: "client no",
                      major: null,
                      pointer: "/schema/0/properties/3",
                    },
                  ],
                }),
              ],
              next_cursor: "next",
            }
          : {
              bound: [
                impactContractFixture({
                  contract_id: "contract-3",
                  version_id: "version-3",
                  name: "Payments",
                }),
              ],
              new_matches: [],
              next_cursor: null,
            },
      );
    });
    const dialog = await openApprove();
    const bound = await within(dialog).findByRole("list", {
      name: "Bound to the current version",
    });
    expect(within(bound).getByText(/Orders 1\.2\.0/)).toBeInTheDocument();
    const matches = within(dialog).getByRole("list", {
      name: "Would newly match",
    });
    expect(within(matches).getByText(/client_no/)).toBeInTheDocument();
    expect(within(dialog).queryByText(/\d+ contracts?/)).toBeNull();
    await user.click(within(dialog).getByRole("button", { name: "Show more" }));
    expect(await within(dialog).findByText(/Payments/)).toBeInTheDocument();
    expect(
      within(dialog).queryByRole("button", { name: "Show more" }),
    ).toBeNull();
  });

  it("says nothing visible is affected", async () => {
    renderDialog(() =>
      HttpResponse.json({ bound: [], new_matches: [], next_cursor: null }),
    );
    const dialog = await openApprove();
    expect(
      await within(dialog).findByText("No contract you can see is affected"),
    ).toBeInTheDocument();
  });

  it("keeps Approve usable while the preview loads", async () => {
    renderDialog(async () => {
      await delay("infinite");
      return HttpResponse.json({});
    });
    const dialog = await openApprove();
    expect(
      within(dialog).getByRole("button", { name: "Approve version" }),
    ).toBeEnabled();
  });

  it("shows a refusal inside the dialog and keeps Approve usable", async () => {
    renderDialog(() =>
      HttpResponse.json(
        {
          type: "urn:dc:problem:service-unavailable",
          title: "Contracts unavailable",
          status: 503,
          detail: "Try again.",
        },
        {
          status: 503,
          headers: { "Content-Type": "application/problem+json" },
        },
      ),
    );
    const dialog = await openApprove();
    expect(
      await within(dialog).findByText("Service temporarily unavailable"),
    ).toBeInTheDocument();
    expect(
      within(dialog).getByRole("button", { name: "Approve version" }),
    ).toBeEnabled();
  });

  it("does not ask for the preview again once the proposal is approved", async () => {
    // The preview answers only for a pending proposal: a refetch after the decision is a 409.
    const user = userEvent.setup();
    let impactCalls = 0;
    renderDialog(() => {
      impactCalls += 1;
      return HttpResponse.json({
        bound: [],
        new_matches: [],
        next_cursor: null,
      });
    }, [
      http.post("*/api/v1/glossary/proposals/:id/approve", () =>
        HttpResponse.json(termFixture()),
      ),
    ]);
    const dialog = await openApprove();
    await within(dialog).findByText("No contract you can see is affected");
    await user.click(
      within(dialog).getByRole("button", { name: "Approve version" }),
    );
    expect(await screen.findByText(/ approved$/)).toBeVisible();
    expect(impactCalls).toBe(1);
  });
});
