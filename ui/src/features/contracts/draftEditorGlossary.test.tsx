// The draft editor's Glossary panel (Phase 21 PICK-01, PICK-02, PICK-06): the toolbar button opens
// the panel, a search lists approved terms, a term shows its meaning, type, classification and
// owner, and "Insert column" writes only the new column into the buffer as an unsaved change.
// Walked as an editor and as a Global admin, and closed with the button and with Escape.
// The glossary hints (PICK-03..05, PICK-07): a look-alike column is a warning marker and a findings
// row before any validation, edits are debounced, an unparsable buffer keeps the last hints, the
// hints never disable Save, Validate or Publish, and an accepted suggestion selects its term.
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Me } from "@/api/types";
import type {
  CodeEditorProps,
  EditorAssist,
} from "@/features/editor/CodeEditor";
import type {
  TermMatches,
  TermMatchesBody,
} from "@/features/glossary/picker/glossaryHints";
import { FindingsPanel } from "./FindingsPanel";
import type { UnifiedFinding } from "./report";
import { tokenStore } from "@/auth/tokenStore";
import { http, HttpResponse } from "@/test/msw";
import { termFixture, termListItemFixture } from "@/test/glossary-fixtures";
import { makeFolder, makeMe, renderApp, rootFolder } from "@/test/renderApp";

vi.setConfig({ testTimeout: 30000 });

// The plain test editor ignores `assist` (Monaco only); keep the last one the page passed so a test
// can run its suggestions as Monaco would.
const captured = vi.hoisted(() => ({
  assist: undefined as EditorAssist | undefined,
}));
vi.mock("@/features/editor/CodeEditor", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("@/features/editor/CodeEditor")>();
  return {
    ...actual,
    CodeEditor: (props: CodeEditorProps) => {
      captured.assist = props.assist;
      return actual.CodeEditor(props);
    },
  };
});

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

const NO_MATCHES: TermMatches = { columns: [], bindings: [] };

function renderDraft(
  me: Me,
  {
    doc = DOC,
    permissions = EDITOR_PERMISSIONS,
    matches = () => NO_MATCHES,
  }: {
    doc?: string;
    permissions?: string[];
    matches?: (body: TermMatchesBody) => TermMatches;
  } = {},
) {
  const searches: URLSearchParams[] = [];
  const matchBodies: TermMatchesBody[] = [];
  renderApp("/contracts/c-1/drafts/d-1", {
    me,
    folders,
    permissions,
    handlers: [
      http.post("*/api/v1/glossary/term-matches", async ({ request }) => {
        const body = (await request.json()) as TermMatchesBody;
        matchBodies.push(body);
        return HttpResponse.json(matches(body));
      }),
      http.get(API, () => HttpResponse.json(contract)),
      http.get(`${API}/drafts/d-1`, () => HttpResponse.json(draft)),
      http.get(
        `${API}/drafts/d-1/document`,
        () =>
          new HttpResponse(doc, {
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
  return { searches, matchBodies };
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

const HINT_PERMISSIONS = [
  ...EDITOR_PERMISSIONS,
  "contract:publish",
  "glossary:read-approved",
];

const LOOK_ALIKE_DOC = DOC.replace(
  "        logicalType: string\n",
  "        logicalType: string\n      - name: cust_id\n",
);

function lookAlike(body: TermMatchesBody): TermMatches {
  return {
    columns: (body.columns ?? [])
      .filter((column) => column.startsWith("cust_id"))
      .map((column) => ({
        column,
        more: false,
        terms: [
          {
            id: "term-1",
            name: "Customer ID",
            state: "approved",
            major: 1,
            matched_on: "abbreviation" as const,
            logical_type: "string",
            classification: "internal",
            meaning_preview:
              "The number that identifies one customer across systems.",
          },
        ],
      })),
    bindings: [],
  };
}

const lookAlikeRow = (column = "cust_id") =>
  `Column ${column} looks like the glossary term Customer ID: it equals the term's abbreviation. Link the column if it means the same.`;

function pause(ms: number) {
  return act(
    () =>
      new Promise<void>((resolve) => {
        setTimeout(resolve, ms);
      }),
  );
}

describe.each([
  ["an editor", editor],
  ["a Global admin", makeMe()],
])("glossary hints as %s", (_persona, me) => {
  it("marks an unlinked look-alike column and lists it before any validation, blocking nothing", async () => {
    const { matchBodies } = renderDraft(me, {
      doc: LOOK_ALIKE_DOC,
      permissions: HINT_PERMISSIONS,
      matches: lookAlike,
    });
    await editorBox();
    const panel = await screen.findByRole("region", {
      name: "Glossary hints",
    });
    const row = within(panel).getByText(lookAlikeRow()).closest("tr");
    if (!row) throw new Error("no findings row");
    expect(within(row).getByText("Warning")).toBeVisible();
    expect(within(row).getByText("Glossary")).toBeVisible();
    expect(
      within(row).getByRole("button", { name: "Go to line 11" }),
    ).toBeVisible();
    expect(matchBodies[0]).toEqual({
      folder_id: "ledger-id",
      columns: ["order_id", "cust_id"],
      bindings: [],
    });
    // Hints are warnings only: Validate and Publish stay as they are without them.
    expect(
      screen.getByRole("button", { name: "Validate draft" }),
    ).toBeEnabled();
    expect(screen.getByRole("button", { name: "Publish" })).toBeEnabled();
  });

  it("waits for a pause in typing and keeps the last hints while the buffer does not parse", async () => {
    const user = userEvent.setup();
    const { matchBodies } = renderDraft(me, {
      doc: LOOK_ALIKE_DOC,
      permissions: HINT_PERMISSIONS,
      matches: lookAlike,
    });
    const box = await editorBox();
    await screen.findByText(lookAlikeRow());
    const end = LOOK_ALIKE_DOC.indexOf("cust_id") + "cust_id".length;
    await user.type(box, "xyz", {
      initialSelectionStart: end,
      initialSelectionEnd: end,
    });
    await waitFor(() => {
      expect(matchBodies.at(-1)?.columns).toContain("cust_idxyz");
    });
    // No request for a half-typed name: the editor asked once after the pause.
    const sent = matchBodies.flatMap((body) => body.columns ?? []);
    expect(sent).not.toContain("cust_idx");
    expect(sent).not.toContain("cust_idxy");
    expect(await screen.findByText(lookAlikeRow("cust_idxyz"))).toBeVisible();

    const count = matchBodies.length;
    // "[[" types one "[" (user-event key syntax): an unclosed flow list does not parse.
    await user.type(box, "{Enter}  - [[", {
      initialSelectionStart: box.value.length,
      initialSelectionEnd: box.value.length,
    });
    await pause(900);
    expect(matchBodies).toHaveLength(count);
    expect(screen.getByText(lookAlikeRow("cust_idxyz"))).toBeVisible();
    expect(screen.getByRole("button", { name: "Save draft" })).toBeEnabled();
  });

  it("selects an accepted suggestion's term in the Glossary panel without writing more than the name", async () => {
    renderDraft(me, { permissions: HINT_PERMISSIONS });
    const box = await editorBox();
    await waitFor(() => {
      expect(captured.assist).toBeDefined();
    });
    const assist = captured.assist as EditorAssist;
    const start = DOC.indexOf("order_id");
    const typed = `${DOC.slice(0, start)}cu${DOC.slice(start + "order_id".length)}`;
    const items = await assist.suggest(typed, start + 2);
    expect(items.map((item) => [item.label, item.insertText])).toEqual([
      ["Customer ID", "customer_id"],
    ]);
    act(() => {
      items[0]?.onAccept?.();
    });
    const panel = await screen.findByRole("complementary", {
      name: "Glossary",
    });
    expect(
      await within(panel).findByRole("heading", { name: "Customer ID" }),
    ).toBeVisible();
    expect(screen.getByRole("button", { name: "Glossary" })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    // Accepting only selects the term: the page buffer is unchanged, so nothing is unsaved.
    expect(box.value).toBe(DOC);
    expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();
  });
});

describe("glossary hints without the folder's glossary read", () => {
  it("asks for no hints", async () => {
    const { matchBodies } = renderDraft(editor, { doc: LOOK_ALIKE_DOC });
    await editorBox();
    await pause(900);
    expect(matchBodies).toEqual([]);
    expect(screen.queryByRole("region", { name: "Glossary hints" })).toBeNull();
  });
});

describe("FindingsPanel live rows", () => {
  const live: UnifiedFinding = {
    id: "glossary-1",
    group: "warning",
    severity: "Warning",
    source: "Glossary",
    ruleKey: null,
    message: "Column cust_id looks like the glossary term Customer ID.",
    pointer: "/schema/0/properties/1/name",
    mode: null,
    paused: false,
  };
  const server: UnifiedFinding = {
    ...live,
    id: "s-1",
    group: "blocking",
    severity: "Error",
    source: "ODCS schema",
    message: "Missing required property.",
  };

  it("keeps live rows visible while stale server findings collapse", () => {
    render(
      <FindingsPanel
        findings={[server]}
        stale={{ revision: 3 }}
        live={[live]}
        liveLocate={() => ({
          line: 4,
          column: 1,
          endLine: 4,
          endColumn: 5,
          atParent: false,
        })}
        onReveal={vi.fn()}
      />,
    );
    expect(screen.getByText(live.message)).toBeVisible();
    expect(screen.getByRole("heading", { name: "Warnings (1)" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Go to line 4" })).toBeVisible();
    expect(screen.queryByText(server.message)).toBeNull();
  });

  it("lists live rows in their group beside current server findings", () => {
    render(
      <FindingsPanel
        findings={[
          server,
          { ...server, id: "s-2", group: "warning", severity: "Warning" },
        ]}
        live={[live]}
      />,
    );
    expect(screen.getByRole("heading", { name: "Warnings (2)" })).toBeVisible();
    expect(screen.getByText(live.message)).toBeVisible();
    expect(screen.queryByText("No findings. Every check passed.")).toBeNull();
  });
});

describe("glossary hint rows and focus", () => {
  it("goes to the hinted line from the hints panel before any validation", async () => {
    const user = userEvent.setup();
    renderDraft(editor, {
      doc: LOOK_ALIKE_DOC,
      permissions: HINT_PERMISSIONS,
      matches: lookAlike,
    });
    const box = await editorBox();
    const panel = await screen.findByRole("region", {
      name: "Glossary hints",
    });
    await user.click(
      await within(panel).findByRole("button", { name: "Go to line 11" }),
    );
    expect(box).toHaveFocus();
    expect(box.selectionStart).toBe(
      LOOK_ALIKE_DOC.lastIndexOf("\n", LOOK_ALIKE_DOC.indexOf("cust_id")) + 1,
    );
  });

  it("returns focus to the full-screen Glossary button when the panel closes there", async () => {
    const user = userEvent.setup();
    renderDraft(editor);
    await editorBox();
    await user.click(screen.getByRole("button", { name: "Expand editor" }));
    const dialog = await screen.findByRole("dialog");
    const toggle = within(dialog).getByRole("button", { name: "Glossary" });
    await user.click(toggle);
    const panel = within(dialog).getByRole("complementary", {
      name: "Glossary",
    });
    await user.click(within(panel).getByRole("button", { name: /close/i }));
    expect(toggle).toHaveFocus();
  });
});
