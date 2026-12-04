// The Glossary panel's writes and refusals in the draft editor (Phase 21 PICK-02, PICK-06, PICK-07):
// Link binds only an unbound column and keeps the author's keys, every refusal turns its button off
// with a reason, a Proposed term is usable under a warning with the proposal's major, a JSON
// v3.1.0 draft gets the 3.1 shape, and an editor who may read no proposal sees an empty Proposed
// list with nothing else changed.
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { RequestHandler } from "msw";
import type { Folder, Me } from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import { http, HttpResponse, server } from "@/test/msw";
import {
  proposedTermFixture,
  termFixture,
  termListItemFixture,
} from "@/test/glossary-fixtures";
import { makeFolder, makeMe, renderApp, rootFolder } from "@/test/renderApp";
import { glossaryCopy } from "../copy";

vi.setConfig({ testTimeout: 30000 });

const copy = glossaryCopy.picker;
const API = "*/api/v1/contracts/contracts/c-1";
const ledger = makeFolder({
  id: "ledger-id",
  kind: "team",
  slug: "ledger",
  display_name: "Ledger",
  path: "ledger",
});
const BOUND_ID = "0193a5b2-0000-7000-8000-0000000000aa";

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

function yamlDoc(apiVersion: string, schema: string[]): string {
  return [
    `apiVersion: ${apiVersion}`,
    "kind: DataContract",
    "id: urn:acme:ledger:orders",
    "version: 1.1.0",
    "status: active",
    ...schema,
    "",
  ].join("\n");
}

const COLUMNS = [
  "schema:",
  "  - name: orders",
  "    properties:",
  "      - name: order_id",
  "        logicalType: string",
  "      - name: customer",
  "        logicalType: string",
  "        authoritativeDefinitions:",
  "          - type: glossary",
  `            url: https://contractum.example/api/v1/glossary/terms/${BOUND_ID}/versions/1`,
];

function renderDraft({
  doc,
  mediaType = "application/yaml",
  me = makeMe(),
  proposals = true,
  folders = [rootFolder, ledger],
  extra = [],
  permissions = ["contract:read", "contract:read-metadata", "contract:update"],
}: {
  doc: string;
  mediaType?: string;
  me?: Me;
  permissions?: string[];
  /** False: the API answers no proposals (the caller may read none). */
  proposals?: boolean;
  folders?: Folder[];
  /** Handlers that win over the defaults. */
  extra?: RequestHandler[];
}) {
  const searches: URLSearchParams[] = [];
  const proposed: { folderId: string; body: Record<string, unknown> }[] = [];
  const draft = {
    id: "d-1",
    contract_id: "c-1",
    revision: 1,
    etag: '"r1"',
    declared_version: "1.1.0",
    base_version_id: null,
    odcs_api_version: "v3.2.0",
    media_type: mediaType,
    content_sha256: "x",
    size_bytes: 10,
    name: "Orders",
    created_by: "local:admin",
    created_at: "2026-11-02T10:00:00Z",
    updated_by: "local:bob",
    updated_at: "2026-11-02T10:00:00Z",
  };
  renderApp("/contracts/c-1/drafts/d-1", {
    me,
    folders,
    permissions,
    handlers: [
      ...extra,
      http.get("*/api/v1/glossary/similar", () =>
        HttpResponse.json({ items: [] }),
      ),
      http.post(
        "*/api/v1/glossary/folders/:folderId/terms",
        async ({ request, params }) => {
          proposed.push({
            folderId: String(params.folderId),
            body: (await request.json()) as Record<string, unknown>,
          });
          return HttpResponse.json(proposedTermFixture(), { status: 201 });
        },
      ),
      http.get(API, () =>
        HttpResponse.json({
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
          media_type: mediaType,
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
        }),
      ),
      http.get(`${API}/drafts/d-1`, () => HttpResponse.json(draft)),
      http.get(
        `${API}/drafts/d-1/document`,
        () => new HttpResponse(doc, { headers: { "Content-Type": mediaType } }),
      ),
      http.get(`${API}/drafts`, () => HttpResponse.json({ items: [draft] })),
      http.get(`${API}/versions`, () => HttpResponse.json({ items: [] })),
      http.get("*/api/v1/glossary/terms", ({ request }) => {
        const params = new URL(request.url).searchParams;
        searches.push(params);
        const proposed = params.get("state") === "proposed";
        const items = proposed
          ? proposals
            ? [
                termListItemFixture({
                  id: "term-2",
                  name: "Order total",
                  state: "proposed",
                  logical_type: "number",
                  format: null,
                }),
              ]
            : []
          : [termListItemFixture()];
        return HttpResponse.json({ items, letters: [], next_cursor: null });
      }),
      http.get("*/api/v1/glossary/terms/:id", ({ params }) =>
        HttpResponse.json(
          params.id === "term-2" ? proposedTermFixture() : termFixture(),
        ),
      ),
    ],
  });
  return { searches, proposed };
}

async function openTerm(
  doc: string,
  cursorAt: string | number,
  name: RegExp = /Customer ID/,
) {
  const user = userEvent.setup();
  const box = await screen.findByRole<HTMLTextAreaElement>("textbox", {
    name: "Draft 1.1.0 document",
  });
  const at = typeof cursorAt === "number" ? cursorAt : doc.indexOf(cursorAt);
  box.setSelectionRange(at, at);
  await user.click(screen.getByRole("button", { name: "Glossary" }));
  const panel = screen.getByRole("complementary", { name: "Glossary" });
  await user.click(await within(panel).findByRole("button", { name }));
  await within(panel).findByRole("heading", { level: 3 });
  return { user, box, panel };
}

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

describe("Link to this column", () => {
  it("adds the missing term keys and the link to the unbound column only", async () => {
    const doc = yamlDoc("v3.2.0", COLUMNS);
    renderDraft({ doc, me: editor });
    const { user, box, panel } = await openTerm(doc, "order_id");
    expect(
      within(panel).getByText("Column under the cursor: order_id"),
    ).toBeVisible();
    await user.click(
      within(panel).getByRole("button", { name: "Link to this column" }),
    );
    const after = box.value;
    expect(unchangedLength(doc, after)).toBe(doc.length);
    // The author's name and logical type stay, and the link lands in order_id, before customer.
    expect(after).toContain(
      "      - name: order_id\n        logicalType: string\n",
    );
    const link = after.indexOf("/api/v1/glossary/terms/term-1/versions/1");
    expect(link).toBeGreaterThan(after.indexOf("name: order_id"));
    expect(link).toBeLessThan(after.indexOf("- name: customer"));
    expect(after).not.toContain("name: customer_id");
    expect(after).toContain("/api/v1/glossary/terms/term-1/versions/1");
    expect(
      within(panel).getByText(
        "Linked the column to Customer ID. Save the draft to keep it.",
      ),
    ).toBeVisible();
    expect(screen.getByRole("button", { name: "Save draft" })).toBeEnabled();
  });

  it("is off on a column that is already linked, and says why", async () => {
    const doc = yamlDoc("v3.2.0", COLUMNS);
    renderDraft({ doc });
    const { panel } = await openTerm(doc, "name: customer");
    const link = within(panel).getByRole("button", {
      name: "Link to this column",
    });
    expect(link).toBeDisabled();
    expect(link).toHaveAccessibleDescription(copy.refusals["already-bound"]);
    // Insert still works there: it adds a new column after this one.
    expect(
      within(panel).getByRole("button", { name: "Insert column" }),
    ).toBeEnabled();
  });
});

describe("refusals", () => {
  const cases: {
    reason: keyof typeof copy.refusals;
    doc: string;
    cursor: string | number;
    insert: boolean;
  }[] = [
    {
      reason: "not-parsed",
      doc: "apiVersion: v3.2.0\nschema: [\n  - name: a\n",
      cursor: 0,
      insert: false,
    },
    {
      reason: "unsupported-api-version",
      doc: yamlDoc("v3.0.0", COLUMNS),
      cursor: "order_id",
      insert: false,
    },
    {
      reason: "no-schema",
      doc: yamlDoc("v3.2.0", []),
      cursor: 0,
      insert: false,
    },
    {
      reason: "flow-style",
      doc: yamlDoc("v3.2.0", [
        "schema:",
        "  - name: orders",
        "    properties: [{ name: a, logicalType: string }]",
      ]),
      cursor: "name: a",
      insert: false,
    },
    {
      reason: "no-column",
      doc: yamlDoc("v3.2.0", COLUMNS),
      cursor: "name: orders",
      insert: true,
    },
  ];

  it.each(cases)(
    "$reason turns off the actions it blocks, with its reason",
    async ({ reason, doc, cursor, insert }) => {
      renderDraft({ doc });
      const { panel } = await openTerm(doc, cursor);
      const insertButton = within(panel).getByRole("button", {
        name: "Insert column",
      });
      const linkButton = within(panel).getByRole("button", {
        name: "Link to this column",
      });
      if (insert) expect(insertButton).toBeEnabled();
      else expect(insertButton).toBeDisabled();
      expect(linkButton).toBeDisabled();
      // The reason shows on the first action it turns off.
      const target = insert ? linkButton : insertButton;
      expect(target).toHaveAccessibleDescription(copy.refusals[reason]);
      expect(within(panel).getByText(copy.refusals[reason])).toBeVisible();
    },
  );

  it("has words for every refusal reason the engine can give", () => {
    for (const reason of [
      "not-parsed",
      "unsupported-api-version",
      "no-schema",
      "flow-style",
      "already-bound",
      "no-column",
      "unsafe-edit",
    ] as const)
      expect(copy.refusals[reason].length).toBeGreaterThan(0);
  });
});

describe("Proposed terms", () => {
  it("can be inserted under a warning, linking the proposal's major", async () => {
    const doc = yamlDoc("v3.2.0", COLUMNS);
    const { searches } = renderDraft({ doc, me: editor });
    const user = userEvent.setup();
    const box = await screen.findByRole<HTMLTextAreaElement>("textbox", {
      name: "Draft 1.1.0 document",
    });
    const at = doc.indexOf("order_id");
    box.setSelectionRange(at, at);
    await user.click(screen.getByRole("button", { name: "Glossary" }));
    const panel = screen.getByRole("complementary", { name: "Glossary" });
    await user.click(within(panel).getByRole("button", { name: "Proposed" }));
    expect(
      within(panel).getByRole("button", { name: "Proposed" }),
    ).toHaveAttribute("aria-pressed", "true");
    await user.click(
      await within(panel).findByRole("button", { name: /Order total/ }),
    );
    await waitFor(() => {
      expect(searches.at(-1)?.get("state")).toBe("proposed");
    });
    expect(await within(panel).findByText(copy.proposedTitle)).toBeVisible();
    expect(within(panel).getByText(copy.proposedBody)).toBeVisible();
    await user.click(
      within(panel).getByRole("button", { name: "Insert column" }),
    );
    expect(box.value).toContain("- name: order_total");
    expect(box.value).toContain("/api/v1/glossary/terms/term-2/versions/1");
    expect(unchangedLength(doc, box.value)).toBe(doc.length);
  });

  it("is an empty list for an editor who may read no proposal", async () => {
    const doc = yamlDoc("v3.2.0", COLUMNS);
    renderDraft({ doc, me: editor, proposals: false });
    const user = userEvent.setup();
    await screen.findByRole("textbox", { name: "Draft 1.1.0 document" });
    await user.click(screen.getByRole("button", { name: "Glossary" }));
    const panel = screen.getByRole("complementary", { name: "Glossary" });
    expect(
      await within(panel).findByRole("button", { name: /Customer ID/ }),
    ).toBeVisible();
    await user.click(within(panel).getByRole("button", { name: "Proposed" }));
    expect(
      await within(panel).findByText(copy.emptyProposedHeading),
    ).toBeVisible();
    await user.click(within(panel).getByRole("button", { name: "Approved" }));
    expect(
      await within(panel).findByRole("button", { name: /Customer ID/ }),
    ).toBeVisible();
  });
});

describe("a JSON v3.1.0 draft", () => {
  it("gets a quality invalidValues check instead of enum", async () => {
    const doc = `${JSON.stringify(
      {
        apiVersion: "v3.1.0",
        kind: "DataContract",
        id: "urn:acme:ledger:orders",
        version: "1.1.0",
        status: "active",
        schema: [
          {
            name: "orders",
            properties: [{ name: "order_id", logicalType: "string" }],
          },
        ],
      },
      null,
      2,
    )}\n`;
    renderDraft({ doc, mediaType: "application/json" });
    const { user, box, panel } = await openTerm(doc, "order_id");
    await user.click(
      within(panel).getByRole("button", { name: "Insert column" }),
    );
    const after = box.value;
    expect(unchangedLength(doc, after)).toBe(doc.length);
    const parsed = JSON.parse(after) as {
      schema: { properties: Record<string, unknown>[] }[];
    };
    const inserted = parsed.schema[0]?.properties[1];
    expect(inserted?.name).toBe("customer_id");
    expect(inserted).not.toHaveProperty("enum");
    expect(JSON.stringify(inserted?.quality)).toContain("invalidValues");
  });
});

describe("Propose missing term", () => {
  const PROPOSER = [
    "contract:read",
    "contract:read-metadata",
    "contract:update",
    "glossary:read",
    "glossary:propose",
  ];

  async function openPanel(doc: string) {
    const user = userEvent.setup();
    const box = await screen.findByRole<HTMLTextAreaElement>("textbox", {
      name: "Draft 1.1.0 document",
    });
    const at = doc.indexOf("order_id");
    box.setSelectionRange(at, at);
    await user.click(screen.getByRole("button", { name: "Glossary" }));
    const panel = screen.getByRole("complementary", { name: "Glossary" });
    return { user, box, panel };
  }

  it("proposes in a dialog and selects the new Proposed term, leaving the draft as it was", async () => {
    const doc = yamlDoc("v3.2.0", COLUMNS);
    const { proposed } = renderDraft({
      doc,
      me: editor,
      permissions: PROPOSER,
    });
    const { user, box, panel } = await openPanel(doc);
    await user.type(
      within(panel).getByRole("searchbox", { name: "Search terms" }),
      "Order total",
    );
    await user.click(within(panel).getByRole("button", { name: copy.propose }));
    const dialog = await screen.findByRole("dialog", {
      name: copy.proposeTitle,
    });
    // The search text is the name, and the contract's folder the scope.
    expect(within(dialog).getByRole("textbox", { name: "Name" })).toHaveValue(
      "Order total",
    );
    expect(
      within(dialog).getByRole("combobox", { name: "Scope folder" }),
    ).toHaveValue("ledger-id");
    await user.type(
      within(dialog).getByRole("textbox", { name: "Meaning" }),
      "The amount the customer pays for one order.",
    );
    await user.selectOptions(
      within(dialog).getByRole("combobox", { name: "Logical type" }),
      "number",
    );
    await user.click(within(dialog).getByRole("radio", { name: /Internal/ }));
    await user.click(within(dialog).getByRole("radio", { name: "No" }));
    await user.click(
      within(dialog).getByRole("button", { name: "Submit for review" }),
    );

    await waitFor(() => {
      expect(
        screen.queryByRole("dialog", { name: copy.proposeTitle }),
      ).toBeNull();
    });
    expect(proposed).toHaveLength(1);
    expect(proposed[0]?.folderId).toBe("ledger-id");
    expect(proposed[0]?.body.name).toBe("Order total");
    expect(
      await screen.findByText("Order total submitted for review"),
    ).toBeVisible();
    // Still the draft, with the buffer untouched.
    expect(box).toBeInTheDocument();
    expect(box.value).toBe(doc);
    expect(
      within(panel).getByRole("button", { name: "Proposed" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(
      await within(panel).findByRole("heading", {
        level: 3,
        name: "Order total",
      }),
    ).toBeVisible();
    expect(within(panel).getByText(copy.proposedTitle)).toBeVisible();
    await user.click(
      within(panel).getByRole("button", { name: "Insert column" }),
    );
    expect(box.value).toContain("/api/v1/glossary/terms/term-2/versions/1");
  });

  it("cancels without a write, returning focus to the button", async () => {
    const doc = yamlDoc("v3.2.0", COLUMNS);
    const { proposed } = renderDraft({ doc });
    const { user, box, panel } = await openPanel(doc);
    const button = within(panel).getByRole("button", { name: copy.propose });
    await user.click(button);
    const dialog = await screen.findByRole("dialog", {
      name: copy.proposeTitle,
    });
    await user.click(
      within(dialog).getByRole("button", { name: "Discard proposal" }),
    );
    await waitFor(() => {
      expect(
        screen.queryByRole("dialog", { name: copy.proposeTitle }),
      ).toBeNull();
    });
    await waitFor(() => {
      expect(button).toHaveFocus();
    });
    expect(proposed).toHaveLength(0);
    expect(box.value).toBe(doc);
  });

  it("is hidden for a user who may propose in no folder", async () => {
    const doc = yamlDoc("v3.2.0", COLUMNS);
    renderDraft({ doc, me: editor });
    const { panel } = await openPanel(doc);
    expect(
      await within(panel).findByRole("button", { name: /Customer ID/ }),
    ).toBeVisible();
    expect(
      within(panel).queryByRole("button", { name: copy.propose }),
    ).toBeNull();
  });
});

describe("the term detail", () => {
  const doc = yamlDoc("v3.2.0", COLUMNS);

  async function choose(extra: RequestHandler[]) {
    renderDraft({ doc, extra });
    const user = userEvent.setup();
    await screen.findByRole("textbox", { name: "Draft 1.1.0 document" });
    await user.click(screen.getByRole("button", { name: "Glossary" }));
    const panel = screen.getByRole("complementary", { name: "Glossary" });
    await user.click(
      await within(panel).findByRole("button", { name: /Customer ID/ }),
    );
    return { user, panel };
  }

  it("shows the API problem of a term that cannot be read, and goes back", async () => {
    const { user, panel } = await choose([
      http.get("*/api/v1/glossary/terms/:id", () =>
        HttpResponse.json(
          { title: "Term store unavailable", status: 403 },
          {
            status: 403,
            headers: { "content-type": "application/problem+json" },
          },
        ),
      ),
    ]);
    expect(
      await within(panel).findByText("Term store unavailable"),
    ).toBeVisible();
    await user.click(within(panel).getByRole("button", { name: copy.back }));
    expect(
      await within(panel).findByRole("button", { name: /Customer ID/ }),
    ).toBeVisible();
  });

  it("offers no write for a term without a readable version", async () => {
    const { panel } = await choose([
      http.get("*/api/v1/glossary/terms/:id", () =>
        HttpResponse.json(
          termFixture({ current_version: null, proposal: null }),
        ),
      ),
    ]);
    expect(await within(panel).findByText(copy.noVersion)).toBeVisible();
    expect(
      within(panel).queryByRole("button", { name: "Insert column" }),
    ).toBeNull();
  });

  it("writes nothing when the cursor moved to a column that cannot be linked", async () => {
    renderDraft({ doc, me: editor });
    const { user, box, panel } = await openTerm(doc, "order_id");
    const at = doc.indexOf("name: customer");
    box.setSelectionRange(at, at);
    await user.click(
      within(panel).getByRole("button", { name: "Link to this column" }),
    );
    expect(box.value).toBe(doc);
    expect(within(panel).queryByText(/Save the draft to keep it/)).toBeNull();
  });
});

describe("the scope a proposal starts with", () => {
  const folderOf = (id: string, name: string) =>
    makeFolder({ id, kind: "team", slug: id, display_name: name, path: id });
  const billing = folderOf("billing-id", "Billing");
  const sales = folderOf("sales-id", "Sales");
  const grantOn = (folder: Folder) => ({
    grant_id: `g-${folder.id}`,
    folder_id: folder.id,
    folder_path: folder.path,
    role: "editor" as const,
    via_group_id: null,
  });

  async function scope(proposable: Folder[]) {
    const doc = yamlDoc("v3.2.0", COLUMNS);
    renderDraft({
      doc,
      me: makeMe({
        assignments: proposable.map(grantOn),
        global_permissions: [],
      }),
      folders: [rootFolder, ledger, billing, sales],
      permissions: [
        "contract:read",
        "contract:read-metadata",
        "contract:update",
        "glossary:read",
        "glossary:propose",
      ],
    });
    const user = userEvent.setup();
    await screen.findByRole("textbox", { name: "Draft 1.1.0 document" });
    await user.click(screen.getByRole("button", { name: "Glossary" }));
    await user.click(await screen.findByRole("button", { name: copy.propose }));
    const dialog = await screen.findByRole("dialog", {
      name: copy.proposeTitle,
    });
    return within(dialog).findByRole("combobox", { name: "Scope folder" });
  }

  it("is the only folder the caller may propose in", async () => {
    expect(await scope([billing])).toHaveValue("billing-id");
  });

  it("is left open when there are several and none is the contract's", async () => {
    expect(await scope([billing, sales])).toHaveValue("");
  });
});

describe("the panel's states and layouts", () => {
  const ITEMS = "*/api/v1/glossary/terms";

  async function open(handler?: Parameters<typeof server.use>[0]) {
    const doc = yamlDoc("v3.2.0", COLUMNS);
    const { searches } = renderDraft({ doc });
    if (handler) server.use(handler);
    const user = userEvent.setup();
    await screen.findByRole("textbox", { name: "Draft 1.1.0 document" });
    await user.click(screen.getByRole("button", { name: "Glossary" }));
    return { user, searches };
  }

  it("shows a failed search as a problem", async () => {
    await open(
      http.get(ITEMS, () =>
        HttpResponse.json(
          {
            type: "about:blank",
            title: "Unavailable",
            status: 409,
            detail: "Contracts did not answer.",
          },
          {
            status: 409,
            headers: { "content-type": "application/problem+json" },
          },
        ),
      ),
    );
    const panel = screen.getByRole("complementary", { name: "Glossary" });
    expect(
      await within(panel).findByText("Contracts did not answer."),
    ).toBeVisible();
  });

  it("loads more terms, with their meaning, and reports a failed page", async () => {
    let fail = true;
    const { user } = await open(
      http.get(ITEMS, ({ request }) => {
        const cursor = new URL(request.url).searchParams.get("cursor");
        if (cursor !== null && fail) {
          fail = false;
          return HttpResponse.json(
            {
              type: "about:blank",
              title: "Unavailable",
              status: 409,
              detail: "The next page failed.",
            },
            {
              status: 409,
              headers: { "content-type": "application/problem+json" },
            },
          );
        }
        return HttpResponse.json({
          items: [
            cursor === null
              ? termListItemFixture({ meaning_preview: "Who buys." })
              : termListItemFixture({
                  id: "term-9",
                  name: "Zeta code",
                  meaning_preview: "",
                }),
          ],
          letters: [],
          next_cursor: cursor === null ? "1" : null,
        });
      }),
    );
    const panel = screen.getByRole("complementary", { name: "Glossary" });
    expect(await within(panel).findByTitle("Who buys.")).toBeVisible();
    const more = () =>
      within(panel).getByRole("button", { name: copy.loadMore });
    await user.click(more());
    expect(
      await within(panel).findByText("The next page failed."),
    ).toBeVisible();
    await user.click(more());
    expect(
      await within(panel).findByRole("button", { name: /Zeta code/ }),
    ).toBeVisible();
  });

  it("returns to the results from a term when the search changes or with Back", async () => {
    const { user, searches } = await open();
    const panel = screen.getByRole("complementary", { name: "Glossary" });
    const result = () =>
      within(panel).findByRole("button", { name: /Customer ID/ });
    await user.click(await result());
    await within(panel).findByRole("heading", { level: 3 });
    await user.type(
      within(panel).getByRole("searchbox", { name: "Search terms" }),
      "c",
    );
    // The debounced search replaces the rows once, so wait for the settled list.
    await waitFor(() => {
      expect(searches.at(-1)?.get("q")).toBe("c");
    });
    expect(await result()).toBeVisible();
    expect(within(panel).queryByRole("heading", { level: 3 })).toBeNull();
    await user.click(await result());
    await user.click(
      await within(panel).findByRole("button", { name: /back/i }),
    );
    await waitFor(() => {
      expect(
        within(panel).getByRole("button", { name: /Customer ID/ }),
      ).toBeVisible();
    });
  });

  it("closes with Escape inside the panel, and with its close button", async () => {
    const { user } = await open();
    const panel = () =>
      screen.queryByRole("complementary", { name: "Glossary" });
    await user.click(screen.getByRole("searchbox", { name: "Search terms" }));
    await user.keyboard("a");
    expect(panel()).not.toBeNull();
    await user.keyboard("{Escape}");
    await waitFor(() => {
      expect(panel()).toBeNull();
    });
    await user.click(screen.getByRole("button", { name: "Glossary" }));
    await user.click(screen.getByRole("button", { name: copy.close }));
    await waitFor(() => {
      expect(panel()).toBeNull();
    });
  });

  it("opens as a drawer below 1024px and follows the width", async () => {
    const listeners = new Set<() => void>();
    let wide = false;
    vi.stubGlobal("matchMedia", (query: string) => ({
      get matches() {
        return query === "(min-width: 1024px)" && wide;
      },
      media: query,
      addEventListener: (_: string, listener: () => void) => {
        listeners.add(listener);
      },
      removeEventListener: (_: string, listener: () => void) => {
        listeners.delete(listener);
      },
    }));
    try {
      const { user } = await open();
      const drawer = await screen.findByRole("dialog", { name: "Glossary" });
      expect(screen.queryByRole("complementary")).toBeNull();
      expect(
        await within(drawer).findByRole("button", { name: /Customer ID/ }),
      ).toBeVisible();
      await user.keyboard("{Escape}");
      await waitFor(() => {
        expect(screen.queryByRole("dialog")).toBeNull();
      });
      await user.click(screen.getByRole("button", { name: "Glossary" }));
      await screen.findByRole("dialog", { name: "Glossary" });
      wide = true;
      act(() => {
        for (const listener of listeners) listener();
      });
      expect(
        await screen.findByRole("complementary", { name: "Glossary" }),
      ).toBeVisible();
      expect(screen.queryByRole("dialog")).toBeNull();
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe("an empty glossary", () => {
  it("says that no approved term was found", async () => {
    renderDraft({ doc: yamlDoc("v3.2.0", COLUMNS) });
    server.use(
      http.get("*/api/v1/glossary/terms", () =>
        HttpResponse.json({ items: [], letters: [], next_cursor: null }),
      ),
    );
    const user = userEvent.setup();
    await screen.findByRole("textbox", { name: "Draft 1.1.0 document" });
    await user.click(screen.getByRole("button", { name: "Glossary" }));
    expect(await screen.findByText(copy.emptyApprovedHeading)).toBeVisible();
  });
});
