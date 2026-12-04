// The term page's More actions through the real router: which items each caller sees (owner,
// owner-group member, data steward, reader, proposer of the waiting change, glossary:deprecate
// holder), Copy term link with the stable address, the deprecate confirmation and the overdue
// notice's Confirm still valid.
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { RequestHandler } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { GlossaryTerm, Me } from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import { termFixture, termVersionFixture } from "@/test/glossary-fixtures";
import { http, HttpResponse } from "@/test/msw";
import { makeFolder, makeMe, renderApp, rootFolder } from "@/test/renderApp";
import { ownsTerm, pendingOf } from "./TermActions";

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
const STEWARD = [...EDITOR, "glossary:approve", "glossary:deprecate"];
const ME = "local:11111111-1111-4111-8111-111111111111";

function renderTerm(
  term: GlossaryTerm,
  {
    permissions = READER,
    me = makeMe(),
    extra = [] as RequestHandler[],
  }: { permissions?: string[]; me?: Me; extra?: RequestHandler[] } = {},
) {
  return renderApp("/glossary/terms/term-1", {
    me,
    folders,
    permissions,
    handlers: [
      ...extra,
      http.get("*/api/v1/glossary/terms/:id", () => HttpResponse.json(term)),
    ],
  });
}

async function menuItems(actor: ReturnType<typeof userEvent.setup>) {
  await screen.findByRole("heading", { level: 1, name: "Customer ID" });
  await actor.click(
    await screen.findByRole("button", { name: "More actions" }),
  );
  const menu = await screen.findByRole("menu");
  return within(menu)
    .getAllByRole("menuitem")
    .map((item) => item.textContent);
}

describe("ownership and the waiting proposal", () => {
  it("knows the owner as the user or a member of the owner group", () => {
    const me = makeMe({
      groups: [{ id: "g-1", type: "local_group", display_name: "Data" }],
    });
    expect(ownsTerm(me, { type: "user", id: ME })).toBe(true);
    expect(ownsTerm(me, { type: "local_group", id: "g-1" })).toBe(true);
    expect(ownsTerm(me, { type: "entra_group", id: "g-1" })).toBe(false);
    expect(ownsTerm(me, { type: "user", id: "local:other" })).toBe(false);
    expect(ownsTerm(undefined, { type: "user", id: ME })).toBe(false);
  });

  it("finds a waiting change, or the new term itself", () => {
    expect(pendingOf(termFixture())).toBeNull();
    expect(
      pendingOf(
        termFixture({
          pending_proposal: {
            version_id: "v-2",
            version: "1.1",
            proposed_by: ME,
            proposed_at: "2026-12-01T09:00:00Z",
          },
        }),
      ),
    ).toEqual({ versionId: "v-2", proposedBy: ME });
    expect(
      pendingOf(
        termFixture({
          state: "proposed",
          current_version: null,
          proposal: termVersionFixture({ id: "v-9", proposed_by: ME }),
        }),
      ),
    ).toEqual({ versionId: "v-9", proposedBy: ME });
  });
});

describe("term page More actions", () => {
  it("gives a reader only Copy term link", async () => {
    const actor = userEvent.setup();
    renderTerm(termFixture());
    expect(await menuItems(actor)).toEqual(["Copy term link"]);
  });

  it("lets the owner confirm the term still valid", async () => {
    const actor = userEvent.setup();
    renderTerm(
      termFixture({
        current_version: termVersionFixture({
          owner: { type: "user", id: ME },
        }),
      }),
    );
    expect(await menuItems(actor)).toEqual([
      "Confirm still valid",
      "Copy term link",
    ]);
  });

  it("gives a data steward confirm and deprecate", async () => {
    const actor = userEvent.setup();
    renderTerm(termFixture(), { permissions: STEWARD });
    expect(await menuItems(actor)).toEqual([
      "Confirm still valid",
      "Copy term link",
      "Deprecate term",
    ]);
  });

  it("offers Withdraw proposal to the proposer of the waiting change only", async () => {
    const actor = userEvent.setup();
    const pending = {
      version_id: "v-2",
      version: "1.1",
      proposed_by: ME,
      proposed_at: "2026-12-01T09:00:00Z",
    };
    renderTerm(termFixture({ pending_proposal: pending }), {
      permissions: EDITOR,
    });
    expect(await menuItems(actor)).toEqual([
      "Copy term link",
      "Withdraw proposal",
    ]);
  });

  it("hides Withdraw proposal from a proposer who may no longer propose", async () => {
    const actor = userEvent.setup();
    renderTerm(
      termFixture({
        pending_proposal: {
          version_id: "v-2",
          version: "1.1",
          proposed_by: ME,
          proposed_at: "2026-12-01T09:00:00Z",
        },
      }),
      { permissions: [...READER, "glossary:read"] },
    );
    expect(await menuItems(actor)).toEqual(["Copy term link"]);
  });

  it("hides Withdraw proposal from anyone else", async () => {
    const actor = userEvent.setup();
    renderTerm(
      termFixture({
        pending_proposal: {
          version_id: "v-2",
          version: "1.1",
          proposed_by: "local:eve",
          proposed_at: "2026-12-01T09:00:00Z",
        },
      }),
      { permissions: EDITOR },
    );
    expect(await menuItems(actor)).toEqual(["Copy term link"]);
  });

  it("renders no menu for a proposal with nothing the caller can use", async () => {
    renderTerm(
      termFixture({
        state: "proposed",
        stable_url: null,
        current_version: null,
        proposal: termVersionFixture({
          state: "proposed",
          proposed_by: "local:eve",
          stable_url: null,
        }),
      }),
    );
    await screen.findByRole("heading", { level: 1, name: "Customer ID" });
    expect(screen.queryByRole("button", { name: "More actions" })).toBeNull();
  });

  it("copies the stable term link", async () => {
    const actor = userEvent.setup();
    renderTerm(termFixture());
    await menuItems(actor);
    await actor.click(screen.getByRole("menuitem", { name: "Copy term link" }));
    expect(await screen.findByText("Term link copied")).toBeVisible();
    expect(await navigator.clipboard.readText()).toBe(
      `${window.location.origin}/api/v1/glossary/terms/term-1/versions/1`,
    );
  });

  it("shows the link to copy by hand when the clipboard refuses", async () => {
    const actor = userEvent.setup();
    renderTerm(termFixture());
    await menuItems(actor);
    vi.spyOn(navigator.clipboard, "writeText").mockRejectedValueOnce(
      new Error("denied"),
    );
    await actor.click(screen.getByRole("menuitem", { name: "Copy term link" }));
    expect(
      await screen.findByText(
        "The clipboard is unavailable. Copy the term link from here.",
      ),
    ).toBeVisible();
    expect(
      screen.getByText(
        `${window.location.origin}/api/v1/glossary/terms/term-1/versions/1`,
      ),
    ).toBeVisible();
  });

  it("deprecates the term after the confirmation", async () => {
    const actor = userEvent.setup();
    let deprecated = false;
    renderTerm(termFixture(), {
      permissions: STEWARD,
      extra: [
        http.post("*/api/v1/glossary/terms/:id/deprecate", () => {
          deprecated = true;
          return HttpResponse.json(termFixture({ state: "deprecated" }));
        }),
      ],
    });
    await menuItems(actor);
    await actor.click(screen.getByRole("menuitem", { name: "Deprecate term" }));
    const dialog = await screen.findByRole("alertdialog", {
      name: "Deprecate Customer ID?",
    });
    expect(dialog).toHaveTextContent(
      "Contracts that already use it keep resolving and show a warning. No one can use it for new columns. You cannot undo this.",
    );
    expect(
      within(dialog).getByRole("button", { name: "Keep term" }),
    ).toHaveFocus();
    await actor.click(
      within(dialog).getByRole("button", { name: "Deprecate term" }),
    );
    expect(await screen.findByText("Customer ID deprecated")).toBeVisible();
    expect(deprecated).toBe(true);
  });

  it("offers Confirm still valid in the overdue notice to the owner", async () => {
    const actor = userEvent.setup();
    renderTerm(
      termFixture({
        review_by: "2020-01-01",
        current_version: termVersionFixture({
          owner: { type: "user", id: ME },
        }),
      }),
    );
    expect(
      await screen.findByText("Review overdue since 1 Jan 2020"),
    ).toBeVisible();
    await actor.click(
      screen.getByRole("button", { name: "Confirm still valid" }),
    );
    expect(
      await screen.findByRole("dialog", {
        name: "Confirm Customer ID is still valid?",
      }),
    ).toBeVisible();
  });

  it("leaves Confirm still valid out of the overdue notice for a reader", async () => {
    renderTerm(termFixture({ review_by: "2020-01-01" }));
    expect(
      await screen.findByText("Review overdue since 1 Jan 2020"),
    ).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Confirm still valid" }),
    ).toBeNull();
  });
});
