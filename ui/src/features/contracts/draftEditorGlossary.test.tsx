// The draft editor's Glossary panel (Phase 21 PICK-01, PICK-02, PICK-06): the toolbar button opens
// the panel, a search lists approved terms, a term shows its meaning, type, classification and
// owner, and "Insert column" writes only the new column into the buffer as an unsaved change.
// Walked as an editor and as a Global admin, and closed with the button and with Escape.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Me } from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import { http, HttpResponse } from "@/test/msw";
import { termFixture, termListItemFixture } from "@/test/glossary-fixtures";
import { makeFolder, makeMe, renderApp, rootFolder } from "@/test/renderApp";

vi.setConfig({ testTimeout: 30000 });

const API = "*/api/v1/contracts/contracts/c-1";
const ledger = makeFolder({
  id: "ledger-id",
  kind: "team",
  slug: "ledger",
  display_name: "Ledger",
  path: "ledger",
});
const folders = [rootFolder, ledger];
const EDITOR_PERMISSIONS = [
  "contract:read",
  "contract:read-metadata",
  "contract:update",
  "glossary:read",
];

const DOC = [
  "apiVersion: v3.2.0",
  "kind: DataContract",
  "id: urn:acme:ledger:orders",
  "version: 1.1.0",
  "status: active",
  "schema:",
  "  - name: orders",
  "    properties:",
  "      - name: order_id",
  "        logicalType: string",
  "",
].join("\n");

const contract = {
  id: "c-1",
  folder_id: "ledger-id",
  organization_id: "ledger-id",
  odcs_id: "urn:acme:ledger:orders",
  notation: "odcs",
  name: "Orders",
  status: "active",
  api_version: "v3.2.0",
  domain: null,
  tags: [],
  media_type: "application/yaml",
  content_sha256: null,
  size_bytes: null,
  content_redacted: false,
  template: null,
  origin: null,
  version: { number: 2, state: "draft", deprecated: false },
  latest_version: null,
  created_by: "local:admin",
  created_at: "2026-11-01T10:00:00Z",
  updated_by: "local:admin",
  updated_at: "2026-11-02T10:00:00Z",
};

const draft = {
  id: "d-1",
  contract_id: "c-1",
  revision: 1,
  etag: '"r1"',
  declared_version: "1.1.0",
  base_version_id: null,
  odcs_api_version: "v3.2.0",
  media_type: "application/yaml",
  content_sha256: "x",
  size_bytes: 10,
  name: "Orders",
  created_by: "local:admin",
  created_at: "2026-11-02T10:00:00Z",
  updated_by: "local:bob",
  updated_at: "2026-11-02T10:00:00Z",
};

const editor: Me = makeMe({
  assignments: [
    {
      grant_id: "g-2",
      folder_id: "ledger-id",
      folder_path: "ledger",
      role: "editor",
      via_group_id: null,
    },
  ],
  global_permissions: [],
});

function renderDraft(me: Me) {
  const searches: URLSearchParams[] = [];
  renderApp("/contracts/c-1/drafts/d-1", {
    me,
    folders,
    permissions: EDITOR_PERMISSIONS,
    handlers: [
      http.get(API, () => HttpResponse.json(contract)),
      http.get(`${API}/drafts/d-1`, () => HttpResponse.json(draft)),
      http.get(
        `${API}/drafts/d-1/document`,
        () =>
          new HttpResponse(DOC, {
            headers: { "Content-Type": "application/yaml" },
          }),
      ),
      http.get(`${API}/drafts`, () => HttpResponse.json({ items: [draft] })),
      http.get(`${API}/versions`, () => HttpResponse.json({ items: [] })),
      http.get("*/api/v1/glossary/terms", ({ request }) => {
        const params = new URL(request.url).searchParams;
        searches.push(params);
        const q = params.get("q") ?? "";
        const items = "customer".startsWith(q.toLowerCase())
          ? [termListItemFixture()]
          : [];
        return HttpResponse.json({ items, letters: [], next_cursor: null });
      }),
      http.get("*/api/v1/glossary/terms/:id", () =>
        HttpResponse.json(termFixture()),
      ),
    ],
  });
  return { searches };
}

async function editorBox() {
  return screen.findByRole<HTMLTextAreaElement>("textbox", {
    name: "Draft 1.1.0 document",
  });
}

/** The length of the common prefix plus the common suffix of two strings. */
function unchangedLength(before: string, after: string): number {
  let prefix = 0;
  while (prefix < before.length && before[prefix] === after[prefix]) prefix++;
  let suffix = 0;
  while (
    suffix < before.length - prefix &&
    before[before.length - 1 - suffix] === after[after.length - 1 - suffix]
  )
    suffix++;
  return prefix + suffix;
}

afterEach(() => {
  tokenStore.clear();
  vi.restoreAllMocks();
});

describe.each([
  ["an editor", editor],
  ["a Global admin", makeMe()],
])("the Glossary panel as %s", (_persona, me) => {
  it("searches, reads a term and inserts only its column at the cursor", async () => {
    const user = userEvent.setup();
    const { searches } = renderDraft(me);
    const box = await editorBox();
    const toggle = screen.getByRole("button", { name: "Glossary" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();

    await user.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    const panel = screen.getByRole("complementary", { name: "Glossary" });
    expect(toggle).toHaveAttribute("aria-controls", panel.id);

    await user.type(
      within(panel).getByRole("searchbox", { name: "Search terms" }),
      "cust",
    );
    await waitFor(() => {
      expect(searches.at(-1)?.get("q")).toBe("cust");
    });
    const result = await within(panel).findByRole("button", {
      name: /Customer ID/,
    });
    // Approved is the list's default state, so it is not sent.
    expect(searches.at(-1)?.has("state")).toBe(false);

    // The cursor sits on the order_id column.
    const at = DOC.indexOf("order_id");
    box.setSelectionRange(at, at);
    await user.click(result);
    expect(
      await within(panel).findByRole("heading", { name: "Customer ID" }),
    ).toBeVisible();
    expect(
      within(panel).getByText(
        "The number that identifies one customer across systems.",
      ),
    ).toBeVisible();
    expect(within(panel).getByText("uuid")).toBeVisible();
    expect(within(panel).getByText("A, B")).toBeVisible();
    expect(within(panel).getByText("EUR")).toBeVisible();
    expect(within(panel).getByText("Owner")).toBeVisible();
    expect(
      within(panel).getByText("Column under the cursor: order_id"),
    ).toBeVisible();

    await user.click(
      within(panel).getByRole("button", { name: "Insert column" }),
    );
    const after = box.value;
    expect(after).not.toBe(DOC);
    // Only the new column is new: every byte of the old buffer is still in place around it.
    expect(unchangedLength(DOC, after)).toBe(DOC.length);
    expect(after).toContain("- name: customer_id");
    expect(after).toContain("/api/v1/glossary/terms/term-1/versions/1");
    expect(screen.getByRole("button", { name: "Save draft" })).toBeEnabled();
    expect(
      within(panel).getByText(
        "Inserted the Customer ID column. Save the draft to keep it.",
      ),
    ).toBeVisible();
  });

  it("closes with its close button and with Escape, returning focus to Glossary", async () => {
    const user = userEvent.setup();
    renderDraft(me);
    await editorBox();
    const toggle = screen.getByRole("button", { name: "Glossary" });

    await user.click(toggle);
    const panel = screen.getByRole("complementary", { name: "Glossary" });
    await user.click(
      within(panel).getByRole("button", { name: "Close glossary" }),
    );
    expect(
      screen.queryByRole("complementary", { name: "Glossary" }),
    ).toBeNull();
    expect(toggle).toHaveFocus();
    expect(toggle).toHaveAttribute("aria-expanded", "false");

    await user.click(toggle);
    await user.click(
      within(screen.getByRole("complementary", { name: "Glossary" })).getByRole(
        "searchbox",
        { name: "Search terms" },
      ),
    );
    await user.keyboard("{Escape}");
    expect(
      screen.queryByRole("complementary", { name: "Glossary" }),
    ).toBeNull();
    expect(toggle).toHaveFocus();
  });
});

describe("the Glossary panel without edit rights", () => {
  it("is not offered on a read-only draft", async () => {
    renderApp("/contracts/c-1/drafts/d-1", {
      me: editor,
      folders,
      permissions: ["contract:read", "contract:read-metadata"],
      handlers: [
        http.get(API, () => HttpResponse.json(contract)),
        http.get(`${API}/drafts/d-1`, () => HttpResponse.json(draft)),
        http.get(
          `${API}/drafts/d-1/document`,
          () =>
            new HttpResponse(DOC, {
              headers: { "Content-Type": "application/yaml" },
            }),
        ),
        http.get(`${API}/drafts`, () => HttpResponse.json({ items: [draft] })),
        http.get(`${API}/versions`, () => HttpResponse.json({ items: [] })),
      ],
    });
    await editorBox();
    expect(screen.queryByRole("button", { name: "Glossary" })).toBeNull();
  });
});
