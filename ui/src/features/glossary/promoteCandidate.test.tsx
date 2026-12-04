// Promote a candidate through the real router: the dialog prefilled from the fixed meaning (or the
// label and inferred type), the folder choice limited to the candidate's Organization where the
// caller curates, the approval note, the promote call landing on the new Proposed term, 409
// term-name-taken as the Name field's error, and 422 candidate-target-refused through ProblemAlert.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { GlossaryCandidate } from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import { termFixture, termVersionFixture } from "@/test/glossary-fixtures";
import { http, HttpResponse } from "@/test/msw";
import { makeFolder, makeMe, renderApp, rootFolder } from "@/test/renderApp";
import { promotionFolders, promotionPrefill } from "./PromoteCandidateDialog";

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
  parent_id: "acme-id",
  kind: "team",
  slug: "ledger",
  display_name: "Ledger",
  path: "acme/ledger",
});
const globex = makeFolder({
  id: "globex-id",
  slug: "globex",
  display_name: "Globex",
  path: "globex",
});
const folders = [rootFolder, acme, ledger, globex];
const STEWARD = [
  "folder:read",
  "glossary:read-approved",
  "glossary:read",
  "glossary:list",
  "glossary:propose",
  "glossary:curate",
];
/** A Data steward of Acme and of Globex: Globex is outside the candidate's Organization. */
const stewardMe = makeMe({
  assignments: ["acme", "globex"].map((slug) => ({
    grant_id: `g-${slug}`,
    folder_id: `${slug}-id`,
    folder_path: slug,
    role: "data_steward",
    via_group_id: null,
  })),
  global_permissions: [],
});

function candidate(
  overrides: Partial<GlossaryCandidate> = {},
): GlossaryCandidate {
  return {
    id: "c-1",
    label: "customer_id",
    logical_type: "string",
    partition_folder_id: "acme-id",
    sample_keys: ["customer id"],
    state: "open",
    can_act: true,
    meaning: {
      name: "Customer ID",
      definition: "The number that identifies one customer.",
      logical_type: "string",
    },
    merged_into_id: null,
    term_id: null,
    evidence: [],
    ...overrides,
  };
}

function problem(status: number, slug: string, detail: string) {
  return HttpResponse.json(
    { type: `urn:dc:problem:${slug}`, title: "Refused", status, detail },
    { status, headers: { "content-type": "application/problem+json" } },
  );
}

const created = termFixture({
  id: "term-new",
  name: "Customer ID",
  state: "proposed",
  current_version: null,
  proposal: termVersionFixture({
    term_id: "term-new",
    name: "Customer ID",
    state: "proposed",
  }),
});

function renderPromote(
  answer: () => Response = () =>
    HttpResponse.json(
      { candidate_id: "c-1", term_id: "term-new", version_id: "v-new" },
      { status: 201 },
    ),
) {
  const sent: unknown[] = [];
  const view = renderApp("/glossary/candidates/c-1", {
    folders,
    permissions: STEWARD,
    me: stewardMe,
    handlers: [
      http.get("*/api/v1/glossary/review-queue/summary", () =>
        HttpResponse.json({ pending: 0 }),
      ),
      http.get("*/api/v1/glossary/candidates/:candidateId", () =>
        HttpResponse.json(candidate()),
      ),
      http.get("*/api/v1/glossary/similar", () =>
        HttpResponse.json({ items: [] }),
      ),
      http.get("*/api/v1/glossary/terms", () =>
        HttpResponse.json({ items: [], letters: [], next_cursor: null }),
      ),
      http.post(
        "*/api/v1/glossary/candidates/:candidateId/promote",
        async ({ request }) => {
          sent.push(await request.json());
          return answer();
        },
      ),
      http.get("*/api/v1/glossary/terms/:id", () => HttpResponse.json(created)),
    ],
  });
  return { ...view, sent };
}

async function openPromote() {
  await screen.findByRole("heading", { level: 1, name: "customer_id" });
  await userEvent.click(screen.getByRole("button", { name: "Promote…" }));
  const dialog = await screen.findByRole("dialog", {
    name: "Promote customer_id to a proposed term",
  });
  await within(dialog).findByRole("textbox", { name: "Name" });
  return dialog;
}

describe("promotion helpers", () => {
  it("prefills from the fixed meaning, else from the label and inferred type", () => {
    expect(promotionPrefill(candidate())).toEqual({
      name: "Customer ID",
      meaning: "The number that identifies one customer.",
      logicalType: "string",
    });
    expect(
      promotionPrefill(candidate({ meaning: null, logical_type: "varchar" })),
    ).toEqual({ name: "customer_id", meaning: "", logicalType: "" });
    // A column name may be longer than the 120 characters a term name takes.
    expect(
      promotionPrefill(candidate({ meaning: null, label: "c".repeat(128) }))
        .name,
    ).toBe("c".repeat(120));
  });

  it("keeps the curatable folders of the partition and below", () => {
    expect(
      promotionFolders(folders, [acme, ledger, globex], "acme-id").map(
        (folder) => folder.id,
      ),
    ).toEqual(["acme-id", "ledger-id"]);
  });
});

describe("Promote a candidate", () => {
  it("prefills the form, limits the folders and says approval is still needed", async () => {
    renderPromote();
    const dialog = await openPromote();
    expect(dialog).toHaveTextContent("It still needs an approver");
    expect(within(dialog).getByRole("textbox", { name: "Name" })).toHaveValue(
      "Customer ID",
    );
    expect(
      within(dialog).getByRole("textbox", { name: "Meaning" }),
    ).toHaveValue("The number that identifies one customer.");
    expect(
      within(dialog).getByRole("combobox", { name: "Logical type" }),
    ).toHaveValue("string");
    const scope = within(dialog).getByRole("combobox", {
      name: "Scope folder",
    });
    await waitFor(() => {
      expect(scope).toHaveValue("acme-id");
    });
    expect(within(scope).queryByRole("option", { name: /globex/i })).toBeNull();
    expect(within(scope).getByRole("option", { name: /ledger/i })).toBeTruthy();
  });

  it("promotes and lands on the new Proposed term", async () => {
    const user = userEvent.setup();
    const { sent } = renderPromote();
    const dialog = await openPromote();
    await user.click(within(dialog).getByRole("radio", { name: /Internal/ }));
    await user.click(within(dialog).getByRole("radio", { name: "No" }));
    await user.click(
      within(dialog).getByRole("button", { name: "Promote to proposed term" }),
    );
    expect(
      await screen.findByRole("heading", { level: 1, name: /Customer ID/ }),
    ).toBeVisible();
    expect(screen.getAllByText("Proposed").length).toBeGreaterThan(0);
    expect(sent).toEqual([
      expect.objectContaining({
        folder_id: "acme-id",
        name: "Customer ID",
        meaning: "The number that identifies one customer.",
        logical_type: "string",
        classification: "internal",
        pii: false,
        owner: { type: "user", id: stewardMe.principal_id },
      }),
    ]);
  });

  it("shows term-name-taken as the Name field's error", async () => {
    const user = userEvent.setup();
    renderPromote(() =>
      problem(
        409,
        "term-name-taken",
        "An approved term in the same folder chain already uses this name.",
      ),
    );
    const dialog = await openPromote();
    await user.click(within(dialog).getByRole("radio", { name: /Internal/ }));
    await user.click(within(dialog).getByRole("radio", { name: "No" }));
    await user.click(
      within(dialog).getByRole("button", { name: "Promote to proposed term" }),
    );
    await waitFor(() => {
      expect(
        within(dialog).getByRole("textbox", { name: "Name" }),
      ).toHaveAccessibleDescription(
        expect.stringContaining("already uses this name") as string,
      );
    });
    expect(
      screen.getByRole("dialog", {
        name: "Promote customer_id to a proposed term",
      }),
    ).toBeVisible();
  });

  it("shows candidate-target-refused through ProblemAlert", async () => {
    const user = userEvent.setup();
    renderPromote(() =>
      problem(
        422,
        "candidate-target-refused",
        "The folder is outside the candidate's Organization.",
      ),
    );
    const dialog = await openPromote();
    await user.click(within(dialog).getByRole("radio", { name: /Internal/ }));
    await user.click(within(dialog).getByRole("radio", { name: "No" }));
    await user.click(
      within(dialog).getByRole("button", { name: "Promote to proposed term" }),
    );
    expect(
      await within(dialog).findByText(
        "The folder is outside the candidate's Organization.",
      ),
    ).toBeVisible();
  });
});

describe("Promote dialog folder choice", () => {
  function renderFor(
    slugs: string[],
    overrides: Partial<GlossaryCandidate> = {},
    folderWait?: Promise<void>,
  ) {
    return renderApp("/glossary/candidates/c-1", {
      folders,
      permissions: STEWARD,
      me: makeMe({
        global_permissions: [],
        assignments: slugs.map((slug) => ({
          grant_id: `g-${slug}`,
          folder_id: `${slug}-id`,
          folder_path: slug === "ledger" ? "acme/ledger" : slug,
          role: "data_steward",
          via_group_id: null,
        })),
      }),
      handlers: [
        ...(folderWait
          ? [
              http.get("*/api/v1/identity/folders", async () => {
                await folderWait;
                return HttpResponse.json({
                  items: folders,
                  next_cursor: null,
                });
              }),
            ]
          : []),
        http.get("*/api/v1/glossary/candidates/:candidateId", () =>
          HttpResponse.json(candidate(overrides)),
        ),
        http.get("*/api/v1/glossary/similar", () =>
          HttpResponse.json({ items: [] }),
        ),
        http.get("*/api/v1/glossary/terms", () =>
          HttpResponse.json({ items: [], letters: [], next_cursor: null }),
        ),
      ],
    });
  }

  async function scopeValue() {
    const dialog = await openPromote();
    return within(dialog).getByRole("combobox", { name: "Scope folder" });
  }

  it("preselects the only folder the steward curates below the partition", async () => {
    renderFor(["ledger"]);
    const scope = await scopeValue();
    expect(scope).toHaveValue("ledger-id");
  });

  it("preselects nothing when no curated folder is in the candidate's Organization", async () => {
    renderFor(["globex"]);
    const scope = await scopeValue();
    expect(scope).toHaveValue("");
  });

  it("shows a placeholder while the folders load, and closes from the form", async () => {
    let release: () => void = () => undefined;
    const wait = new Promise<void>((resolve) => {
      release = resolve;
    });
    renderFor(["acme"], {}, wait);
    await screen.findByRole("heading", { level: 1, name: "customer_id" });
    await userEvent.click(screen.getByRole("button", { name: "Promote…" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).queryByRole("textbox", { name: "Name" })).toBeNull();
    release();
    await within(dialog).findByRole("textbox", { name: "Name" });
    await userEvent.click(
      within(dialog).getByRole("button", { name: /discard|cancel/i }),
    );
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
  });
});
