// The term form through the real router: proposing a new term (sections, required fields and the
// failed-submit summary, the default owner and scope, the live ODCS preview, success, server field
// errors and the leave confirmation), the similar-term warnings, the related-terms picker, and
// proposing a change (pre-filled values, read-only scope, the change hint, a refused submit and the
// header actions that open the form).
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type {
  GlossarySimilarItem,
  GlossaryTerm,
  GlossaryTermListItem,
  GlossaryTermProposal,
} from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import { termFixture, termVersionFixture } from "@/test/glossary-fixtures";
import { http, HttpResponse } from "@/test/msw";
import { makeFolder, makeMe, renderApp, rootFolder } from "@/test/renderApp";
import { heldAccess } from "@/features/access/useHeldAccess";
import { breakingReasons } from "./copy";
import { bodyOf, proposableFolders, valuesOfVersion } from "./TermForm";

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
const folders = [rootFolder, acme, ledger];
const READER = ["folder:read", "glossary:read-approved"];
const PROPOSER = [...READER, "glossary:read", "glossary:propose"];

function listItem(
  overrides: Partial<GlossaryTermListItem> = {},
): GlossaryTermListItem {
  return {
    id: "term-2",
    name: "Order",
    meaning_preview: "A purchase.",
    logical_type: "string",
    format: null,
    classification: "internal",
    pii: false,
    state: "approved",
    review_by: "2027-12-01",
    overdue: false,
    folder_id: "acme-id",
    organization_id: "acme-id",
    matched: null,
    ...overrides,
  };
}

function problem(status: number, slug: string, body: object = {}) {
  return HttpResponse.json(
    {
      type: `urn:dc:problem:${slug}`,
      title: slug === "validation-error" ? "Validation failed" : "Conflict",
      status,
      ...body,
    },
    {
      status,
      headers: { "Content-Type": "application/problem+json" },
    },
  );
}

type Calls = {
  proposals: { folderId: string; body: GlossaryTermProposal }[];
  changes: GlossaryTermProposal[];
  checks: GlossaryTermProposal[];
  similar: URLSearchParams[];
};

function renderForm(
  path: string,
  {
    permissions = PROPOSER,
    me = makeMe(),
    term = termFixture(),
    similar = [] as GlossarySimilarItem[],
    related = [listItem()],
    relatedCursor = null as string | null,
    propose = (): Response | undefined => undefined,
    change = (): Response | undefined => undefined,
  } = {},
) {
  const calls: Calls = { proposals: [], changes: [], checks: [], similar: [] };
  const created: GlossaryTerm = termFixture({
    id: "term-new",
    state: "proposed",
    current_version: null,
    proposal: termVersionFixture({ term_id: "term-new", state: "proposed" }),
  });
  const view = renderApp(path, {
    folders,
    permissions,
    me,
    handlers: [
      http.get("*/api/v1/glossary/similar", ({ request }) => {
        calls.similar.push(new URL(request.url).searchParams);
        return HttpResponse.json({ items: similar });
      }),
      http.get("*/api/v1/glossary/terms", () =>
        HttpResponse.json({
          items: related,
          letters: [],
          next_cursor: relatedCursor,
        }),
      ),
      http.post(
        "*/api/v1/glossary/folders/:folderId/terms",
        async ({ request, params }) => {
          const body = (await request.json()) as GlossaryTermProposal;
          calls.proposals.push({ folderId: String(params.folderId), body });
          return propose() ?? HttpResponse.json(created, { status: 201 });
        },
      ),
      http.post(
        "*/api/v1/glossary/terms/:id/change-check",
        async ({ request }) => {
          const body = (await request.json()) as GlossaryTermProposal;
          calls.checks.push(body);
          const breaking = body.logical_type !== "string";
          return HttpResponse.json({
            change: breaking ? "breaking" : "minor",
            reason_codes: breaking
              ? ["logical_type_changed"]
              : ["meaning_changed"],
            classification_lowered: false,
            provisional_version: breaking ? "2.0" : "1.1",
          });
        },
      ),
      http.post(
        "*/api/v1/glossary/terms/:id/proposals",
        async ({ request }) => {
          const body = (await request.json()) as GlossaryTermProposal;
          calls.changes.push(body);
          return change() ?? HttpResponse.json(term, { status: 201 });
        },
      ),
      http.get("*/api/v1/glossary/terms/:id", ({ params }) =>
        HttpResponse.json(params.id === "term-new" ? created : term),
      ),
    ],
  });
  return { ...view, calls };
}

/** The page heading, then the form itself (the heading shows while access loads). */
async function formHeading(name = "Propose a term") {
  await screen.findByRole("heading", { level: 1, name });
  return screen.findByRole("textbox", { name: "Name" });
}

const nameBox = () => screen.getByRole("textbox", { name: "Name" });
const meaningBox = () => screen.getByRole("textbox", { name: "Meaning" });

async function fillRequired(user: ReturnType<typeof userEvent.setup>) {
  await user.type(nameBox(), "Customer ID");
  await user.type(
    meaningBox(),
    "The number that identifies one customer across systems.",
  );
  await user.selectOptions(
    screen.getByRole("combobox", { name: "Logical type" }),
    "string",
  );
  await user.click(screen.getByRole("radio", { name: /Internal/ }));
  await user.click(screen.getByRole("radio", { name: "Yes" }));
}

describe("propose a term: the form", () => {
  it("shows the three sections, the helpers and the preview card", async () => {
    renderForm("/glossary/terms/new?folder=acme-id");
    await formHeading();
    for (const name of [
      "Meaning",
      "Technical spec",
      "Governance",
      "ODCS column preview",
    ])
      expect(screen.getByRole("heading", { level: 2, name })).toBeVisible();
    expect(
      screen.getByText(
        "Made-up sample values only. Never paste real customer data.",
      ),
    ).toBeVisible();
    expect(
      screen.getByText(
        "Set when the term is approved: 12 months later by default. The approver can choose another date.",
      ),
    ).toBeVisible();
    expect(screen.getByText("0 / 2,000")).toBeVisible();
    expect(
      screen.getByRole("group", { name: "Classification" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("group", { name: "Personal data (PII)" }),
    ).toBeInTheDocument();
    // No default for the classification and PII; the four levels carry their meaning.
    for (const radio of screen.getAllByRole("radio"))
      expect(radio).not.toBeChecked();
    expect(screen.getByText("Anyone in the company.")).toBeVisible();
    // The preview is not part of the form's fields: it describes the column.
    expect(
      screen.getByRole("complementary", { name: "ODCS column preview" }),
    ).toBeVisible();
  });

  it("defaults the owner to the caller and the scope to ?folder=", async () => {
    renderForm("/glossary/terms/new?folder=acme-id");
    await formHeading();
    expect(screen.getByRole("combobox", { name: "Owner" })).toHaveValue(
      "Ada Admin",
    );
    expect(screen.getByRole("combobox", { name: "Scope folder" })).toHaveValue(
      "acme-id",
    );
  });

  it("preselects the caller's only folder and offers only folders it may propose in", async () => {
    const me = makeMe({
      assignments: [
        {
          grant_id: "g-2",
          folder_id: "ledger-id",
          folder_path: "acme.ledger",
          role: "editor",
          via_group_id: null,
        },
      ],
      global_permissions: [],
    });
    renderForm("/glossary/terms/new", { me });
    await formHeading();
    const scope = await screen.findByRole("combobox", { name: "Scope folder" });
    expect(scope).toHaveValue("ledger-id");
    const options = within(scope)
      .getAllByRole("option")
      .map((option) => option.textContent);
    expect(options).toEqual(["Choose a folder", "Ledger (acme/ledger)"]);
  });

  it("lists the six empty required fields on submit and focuses each through its link", async () => {
    const user = userEvent.setup();
    const { calls } = renderForm("/glossary/terms/new?folder=acme-id");
    await formHeading();
    await user.clear(screen.getByRole("combobox", { name: "Owner" }));
    // No error while typing or before the first submit.
    expect(screen.queryByText(/fields? to submit/)).toBeNull();
    await user.click(screen.getByRole("button", { name: "Submit for review" }));
    const title = await screen.findByText("Fix 6 fields to submit");
    const summary = title.closest("[tabindex='-1']");
    expect(summary).toHaveFocus();
    const links = within(summary as HTMLElement).getAllByRole("link");
    expect(links.map((link) => link.textContent)).toEqual([
      "Name",
      "Meaning",
      "Logical type",
      "Classification",
      "Personal data (PII)",
      "Owner",
    ]);
    await user.click(
      within(summary as HTMLElement).getByRole("link", { name: "Meaning" }),
    );
    expect(meaningBox()).toHaveFocus();
    await user.click(
      within(summary as HTMLElement).getByRole("link", {
        name: "Classification",
      }),
    );
    expect(screen.getByRole("radio", { name: /Public/ })).toHaveFocus();
    await user.click(
      within(summary as HTMLElement).getByRole("link", { name: "Owner" }),
    );
    expect(screen.getByRole("combobox", { name: "Owner" })).toHaveFocus();
    expect(meaningBox()).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByText("Enter what the term means.")).toBeVisible();
    // Fixing a field takes it off the list, and focus stays in the field being fixed.
    await user.type(meaningBox(), "A meaning.");
    expect(await screen.findByText("Fix 5 fields to submit")).toBeVisible();
    expect(meaningBox()).toHaveFocus();
    expect(meaningBox()).toHaveValue("A meaning.");
    await user.click(screen.getByRole("radio", { name: /Internal/ }));
    expect(screen.getByRole("radio", { name: /Internal/ })).toBeChecked();
    expect(screen.getByRole("radio", { name: /Internal/ })).toHaveFocus();
    expect(await screen.findByText("Fix 4 fields to submit")).toBeVisible();
    expect(calls.proposals).toHaveLength(0);
  });

  it("asks for a scope when the caller has several folders and none is chosen", async () => {
    const user = userEvent.setup();
    renderForm("/glossary/terms/new");
    await formHeading();
    await fillRequired(user);
    await user.click(screen.getByRole("button", { name: "Submit for review" }));
    expect(await screen.findByText("Fix 1 field to submit")).toBeVisible();
    expect(
      screen.getByText("Choose the folder the term belongs to."),
    ).toBeVisible();
  });

  it("updates the preview on every keystroke without a request", async () => {
    const user = userEvent.setup();
    const { calls } = renderForm("/glossary/terms/new?folder=acme-id");
    await formHeading();
    const preview = screen.getByRole("complementary", {
      name: "ODCS column preview",
    });
    expect(preview).toHaveTextContent(
      "/api/v1/glossary/terms/<assigned on submit>/versions/1",
    );
    await user.type(nameBox(), "Cu");
    expect(preview).toHaveTextContent("name: cu");
    await user.selectOptions(
      screen.getByRole("combobox", { name: "Logical type" }),
      "integer",
    );
    expect(preview).toHaveTextContent("logicalType: integer");
    // A name under 3 characters asks no similar-term check.
    expect(calls.similar).toHaveLength(0);
    expect(
      within(preview).getByRole("button", { name: "ODCS 3.2.0" }),
    ).toHaveAttribute("aria-pressed", "true");
  });

  it("submits the term, shows the toast and opens the term page", async () => {
    const user = userEvent.setup();
    const { calls, router } = renderForm("/glossary/terms/new?folder=acme-id");
    await formHeading();
    await fillRequired(user);
    await user.type(
      screen.getByRole("textbox", { name: /^Synonyms/ }),
      "Client{Enter}",
    );
    await user.type(
      screen.getByRole("textbox", { name: /^Examples/ }),
      "C-000123{Enter}",
    );
    await user.type(screen.getByRole("textbox", { name: /^Unit/ }), " EUR ");
    await user.click(screen.getByRole("button", { name: "Submit for review" }));
    expect(
      await screen.findByText("Customer ID submitted for review"),
    ).toBeVisible();
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/glossary/terms/term-new");
    });
    expect(calls.proposals).toEqual([
      {
        folderId: "acme-id",
        body: {
          name: "Customer ID",
          meaning: "The number that identifies one customer across systems.",
          synonyms: ["Client"],
          examples: ["C-000123"],
          logical_type: "string",
          format: null,
          allowed_values: [],
          unit: "EUR",
          classification: "internal",
          pii: true,
          owner: {
            type: "user",
            id: "local:11111111-1111-4111-8111-111111111111",
          },
          related_term_ids: [],
        },
      },
    ]);
  });

  it("maps the server's field errors onto their fields and keeps the rest in the alert", async () => {
    const user = userEvent.setup();
    renderForm("/glossary/terms/new?folder=acme-id", {
      propose: () =>
        problem(422, "validation-error", {
          errors: [
            { pointer: "/body/meaning", detail: "Meaning is too vague." },
            { pointer: "/body/owner/id", detail: "Unknown owner." },
            { pointer: "/body", detail: "synonyms must not repeat a value" },
          ],
        }),
    });
    await formHeading();
    await fillRequired(user);
    await user.click(screen.getByRole("button", { name: "Submit for review" }));
    expect(await screen.findByText("Meaning is too vague.")).toBeVisible();
    expect(screen.getByText("Unknown owner.")).toBeVisible();
    expect(screen.getByText("Fix 2 fields to submit")).toBeVisible();
    expect(
      screen.getByText("synonyms must not repeat a value", { exact: false }),
    ).toBeVisible();
    // The values stay.
    expect(nameBox()).toHaveValue("Customer ID");
  });

  it("asks before leaving with unsaved changes", async () => {
    const user = userEvent.setup();
    const { router } = renderForm("/glossary/terms/new?folder=acme-id");
    await formHeading();
    await user.type(nameBox(), "Customer ID");
    await user.click(screen.getByRole("button", { name: "Discard proposal" }));
    const dialog = await screen.findByRole("dialog", {
      name: "Leave without submitting?",
    });
    expect(dialog).toHaveTextContent("Your changes are not saved.");
    await user.click(
      within(dialog).getByRole("button", { name: "Keep editing" }),
    );
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    expect(nameBox()).toHaveValue("Customer ID");
    await user.click(screen.getByRole("button", { name: "Discard proposal" }));
    await user.click(
      within(
        await screen.findByRole("dialog", {
          name: "Leave without submitting?",
        }),
      ).getByRole("button", { name: "Leave page" }),
    );
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/glossary/terms");
    });
  });

  it("leaves an untouched form without asking", async () => {
    const user = userEvent.setup();
    const { router } = renderForm("/glossary/terms/new?folder=acme-id");
    await formHeading();
    await user.click(screen.getByRole("button", { name: "Discard proposal" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/glossary/terms");
    });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("is not available to a caller who may not propose anywhere", async () => {
    renderForm("/glossary/terms/new", { permissions: READER });
    expect(
      await screen.findByText("Not available at your access level"),
    ).toBeVisible();
    expect(screen.queryByRole("textbox", { name: "Name" })).toBeNull();
  });
});

describe("similar terms and related terms", () => {
  const similar: GlossarySimilarItem[] = [
    {
      id: "term-9",
      name: "Customer",
      folder_id: "acme-id",
      state: "approved",
      reason: "similar_to",
      blocking: false,
    },
    {
      id: "term-8",
      name: "Client number",
      folder_id: rootFolder.id,
      state: "proposed",
      reason: "synonym_of",
      blocking: false,
    },
  ];

  it("warns about similar terms under the name after a pause", async () => {
    const user = userEvent.setup();
    const { calls } = renderForm("/glossary/terms/new?folder=acme-id", {
      similar,
    });
    await formHeading();
    await user.type(nameBox(), "custimer");
    const alert = await screen.findByText("Similar terms already exist");
    const box = alert.closest("[role=status]") as HTMLElement;
    const rows = within(box).getAllByRole("listitem");
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent("Customer");
    expect(rows[0]).toHaveTextContent("acme");
    expect(rows[0]).toHaveTextContent("Approved");
    expect(rows[0]).toHaveTextContent("Similar name");
    expect(rows[1]).toHaveTextContent("Company-wide");
    expect(rows[1]).toHaveTextContent("Synonym of Client number");
    const link = within(rows[0] as HTMLElement).getByRole("link", {
      name: /Customer/,
    });
    expect(link).toHaveAttribute("href", "/glossary/terms/term-9");
    expect(link).toHaveAttribute("target", "_blank");
    // One debounced request for the whole word, in the chosen folder.
    expect(calls.similar).toHaveLength(1);
    expect(calls.similar[0]?.get("name")).toBe("custimer");
    expect(calls.similar[0]?.get("folder_id")).toBe("acme-id");
  });

  it("shows an approved term with this name in the chain as the name's error", async () => {
    const user = userEvent.setup();
    const { calls } = renderForm("/glossary/terms/new?folder=acme-id", {
      similar: [
        {
          id: "term-1",
          name: "Customer ID",
          folder_id: "acme-id",
          state: "approved",
          reason: "same_name",
          blocking: true,
        },
      ],
    });
    await formHeading();
    await fillRequired(user);
    expect(
      await screen.findByText(
        "An approved term in acme already uses this name. Choose another name, or propose a change to that term.",
      ),
    ).toBeVisible();
    expect(screen.queryByText("Similar terms already exist")).toBeNull();
    expect(nameBox()).toHaveAttribute("aria-invalid", "true");
    await user.click(screen.getByRole("button", { name: "Submit for review" }));
    expect(await screen.findByText("Fix 1 field to submit")).toBeVisible();
    expect(calls.proposals).toHaveLength(0);
  });

  it("picks related terms from the visible approved terms and sends their ids", async () => {
    const user = userEvent.setup();
    const { calls } = renderForm("/glossary/terms/new?folder=acme-id", {
      related: [
        listItem(),
        listItem({ id: "term-3", name: "Order line", state: "proposed" }),
      ],
    });
    await formHeading();
    await fillRequired(user);
    const picker = screen.getByRole("combobox", { name: /^Related terms/ });
    await user.type(picker, "or");
    const option = await screen.findByRole("option", { name: "Order" });
    // Only approved terms can be related.
    expect(screen.queryByRole("option", { name: "Order line" })).toBeNull();
    await user.click(option);
    const chips = screen.getByRole("list", { name: "Related terms" });
    expect(within(chips).getByText("Order")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Submit for review" }));
    await waitFor(() => {
      expect(calls.proposals[0]?.body.related_term_ids).toEqual(["term-2"]);
    });
  });

  it("says to type more when more terms match than the list holds", async () => {
    const user = userEvent.setup();
    renderForm("/glossary/terms/new?folder=acme-id", {
      relatedCursor: "next",
    });
    await formHeading();
    await user.type(
      screen.getByRole("combobox", { name: /^Related terms/ }),
      "or",
    );
    expect(
      await screen.findAllByText(
        "Showing the first 1 matches. Type more to narrow the list.",
      ),
    ).not.toHaveLength(0);
  });

  it("removes a related term with its chip button", async () => {
    const user = userEvent.setup();
    renderForm("/glossary/terms/new?folder=acme-id");
    await formHeading();
    await user.type(
      screen.getByRole("combobox", { name: /^Related terms/ }),
      "or",
    );
    await user.click(await screen.findByRole("option", { name: "Order" }));
    await user.click(screen.getByRole("button", { name: "Remove Order" }));
    expect(screen.queryByRole("list", { name: "Related terms" })).toBeNull();
  });
});

describe("propose a change", () => {
  const approved = termFixture({
    related: [{ id: "term-2", name: "Order", state: "approved" }],
    current_version: termVersionFixture({
      related_term_ids: ["term-2", "term-hidden"],
    }),
  });

  it("pre-fills every field, keeps the scope read-only and titles the page", async () => {
    renderForm("/glossary/terms/term-1/edit", { term: approved });
    await formHeading("Propose a change to Customer ID");
    expect(nameBox()).toHaveValue("Customer ID");
    expect(meaningBox()).toHaveValue(
      "The number that identifies one customer across systems.",
    );
    expect(screen.getByRole("combobox", { name: "Logical type" })).toHaveValue(
      "string",
    );
    expect(screen.getByRole("radio", { name: /Internal/ })).toBeChecked();
    expect(screen.getByRole("radio", { name: "Yes" })).toBeChecked();
    const scope = screen.getByRole("textbox", { name: "Scope folder" });
    expect(scope).toHaveValue("acme");
    expect(scope).toHaveAttribute("readonly");
    const synonyms = screen.getByRole("list", { name: "Synonyms" });
    expect(within(synonyms).getByText("Client")).toBeVisible();
    // Only the related terms the caller can see.
    const related = screen.getByRole("list", { name: "Related terms" });
    expect(within(related).getAllByRole("listitem")).toHaveLength(1);
    expect(
      screen.getByRole("button", { name: "Submit change for review" }),
    ).toBeVisible();
    // Nothing changed yet: no hint.
    expect(screen.queryByText(/^Expected:/)).toBeNull();
    // The preview links the term's own major.
    expect(
      screen.getByRole("complementary", { name: "ODCS column preview" }),
    ).toHaveTextContent("/api/v1/glossary/terms/term-1/versions/1");
  });

  it("shows the server's change hint after a change, with the breaking reason", async () => {
    const user = userEvent.setup();
    const { calls } = renderForm("/glossary/terms/term-1/edit", {
      term: approved,
    });
    await formHeading("Propose a change to Customer ID");
    await user.type(meaningBox(), " Updated.");
    expect(
      await screen.findByText("Expected: minor change, new version 1.1."),
    ).toBeVisible();
    await user.selectOptions(
      screen.getByRole("combobox", { name: "Logical type" }),
      "integer",
    );
    expect(
      await screen.findByText(
        "Expected: breaking change, new version 2.0, because the logical type changed.",
      ),
    ).toBeVisible();
    expect(
      screen.getByRole("complementary", { name: "ODCS column preview" }),
    ).toHaveTextContent("/api/v1/glossary/terms/term-1/versions/2");
    // The similar-term check leaves the term itself out.
    await user.type(nameBox(), "s");
    await waitFor(() => {
      expect(calls.similar.at(-1)?.get("exclude_term_id")).toBe("term-1");
    });
    expect(calls.checks.length).toBeGreaterThan(0);
  });

  it("submits the change and opens the term page", async () => {
    const user = userEvent.setup();
    const { calls, router } = renderForm("/glossary/terms/term-1/edit", {
      term: approved,
    });
    await formHeading("Propose a change to Customer ID");
    await user.type(meaningBox(), " Updated.");
    await user.click(
      screen.getByRole("button", { name: "Submit change for review" }),
    );
    expect(
      await screen.findByText("Customer ID submitted for review"),
    ).toBeVisible();
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/glossary/terms/term-1");
    });
    expect(calls.changes[0]?.meaning).toBe(
      "The number that identifies one customer across systems. Updated.",
    );
    expect(calls.changes[0]?.related_term_ids).toEqual(["term-2"]);
    expect(calls.changes[0]?.owner).toEqual({ type: "user", id: "local:ada" });
  });

  it("shows a refused change as a ProblemAlert and keeps the values", async () => {
    const user = userEvent.setup();
    renderForm("/glossary/terms/term-1/edit", {
      term: approved,
      change: () =>
        problem(409, "term-has-pending-proposal", {
          detail: "This term already has a proposal waiting for review.",
        }),
    });
    await formHeading("Propose a change to Customer ID");
    await user.type(meaningBox(), " Updated.");
    await user.click(
      screen.getByRole("button", { name: "Submit change for review" }),
    );
    expect(
      await screen.findByText(
        "This term already has a proposal waiting for review.",
      ),
    ).toBeVisible();
    expect(meaningBox()).toHaveValue(
      "The number that identifies one customer across systems. Updated.",
    );
  });

  it("goes back to the term page", async () => {
    const user = userEvent.setup();
    const { router } = renderForm("/glossary/terms/term-1/edit", {
      term: approved,
    });
    await formHeading("Propose a change to Customer ID");
    await user.click(screen.getByRole("button", { name: "Back to term" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/glossary/terms/term-1");
    });
  });

  it("is not available without glossary:propose in the term's folder", async () => {
    renderForm("/glossary/terms/term-1/edit", {
      term: approved,
      permissions: READER,
    });
    expect(
      await screen.findByText("Not available at your access level"),
    ).toBeVisible();
  });

  it("renders NotFound for a term the caller cannot see", async () => {
    renderApp("/glossary/terms/term-x/edit", {
      folders,
      permissions: PROPOSER,
      handlers: [
        http.get("*/api/v1/glossary/terms/:id", () =>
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

describe("the actions that open the form", () => {
  it("offers Propose change on an approved term to a proposer in its folder", async () => {
    renderForm("/glossary/terms/term-1");
    await screen.findByRole("heading", { level: 1, name: "Customer ID" });
    const link = await screen.findByRole("link", { name: "Propose change" });
    expect(link).toHaveAttribute("href", "/glossary/terms/term-1/edit");
  });

  it("hides Propose change from a reader and on a deprecated term", async () => {
    renderForm("/glossary/terms/term-1", { permissions: READER });
    await screen.findByRole("heading", { level: 1, name: "Customer ID" });
    await screen.findByRole("region", { name: "Meaning" });
    expect(screen.queryByRole("link", { name: "Propose change" })).toBeNull();
  });

  it("hides Propose change on a deprecated term", async () => {
    renderForm("/glossary/terms/term-1", {
      term: termFixture({ state: "deprecated" }),
    });
    await screen.findByRole("heading", { level: 1, name: "Customer ID" });
    await screen.findByRole("region", { name: "Meaning" });
    expect(screen.queryByRole("link", { name: "Propose change" })).toBeNull();
  });

  it("offers Propose term on the Glossary to a proposer, with the Scope filter's folder", async () => {
    renderForm("/glossary/terms?folder=acme-id", { related: [] });
    await screen.findByRole("heading", { level: 1, name: "Glossary" });
    const links = await screen.findAllByRole("link", { name: "Propose term" });
    // The header action and the empty state's action.
    expect(links.length).toBeGreaterThanOrEqual(1);
    expect(links[0]).toHaveAttribute(
      "href",
      "/glossary/terms/new?folder=acme-id",
    );
  });

  it("hides Propose term from a reader", async () => {
    renderForm("/glossary/terms", { permissions: READER });
    await screen.findByRole("heading", { level: 1, name: "Glossary" });
    await screen.findByText("Order");
    expect(screen.queryByRole("link", { name: "Propose term" })).toBeNull();
  });
});

describe("form helpers", () => {
  it("builds no body while a required field is missing", () => {
    const values = valuesOfVersion(termVersionFixture(), termFixture(), "Ada");
    expect(bodyOf(values)?.name).toBe("Customer ID");
    expect(bodyOf({ ...values, classification: "" })).toBeNull();
    expect(bodyOf({ ...values, owner: null })).toBeNull();
    expect(bodyOf({ ...values, format: "  " })?.format).toBeNull();
  });

  it("leaves out an owner of an unknown type", () => {
    const values = valuesOfVersion(
      termVersionFixture({ owner: { type: "robot", id: "r-1" } }),
      termFixture(),
      "r-1",
    );
    expect(values.owner).toBeNull();
  });

  it("offers the folders below a granted one, up to a folder that blocks inheritance", () => {
    const team = makeFolder({
      id: "team-id",
      parent_id: "ledger-id",
      kind: "team",
      block_inheritance: true,
    });
    const me = makeMe({ assignments: [] });
    const held = heldAccess(me, [["glossary:propose"]], ["acme-id"]);
    const ids = proposableFolders([rootFolder, acme, ledger, team], held).map(
      (folder) => folder.id,
    );
    expect(ids).toEqual(["acme-id", "ledger-id"]);
    const admin = heldAccess(makeMe(), [], []);
    expect(proposableFolders([rootFolder, acme], admin)).toHaveLength(2);
  });

  it("names the breaking reasons as one phrase", () => {
    expect(breakingReasons(["meaning_changed"])).toBeNull();
    expect(breakingReasons(["unit_changed"])).toBe("the unit changed");
    expect(
      breakingReasons([
        "logical_type_changed",
        "allowed_values_removed",
        "pii_changed",
      ]),
    ).toBe(
      "the logical type changed, allowed values were removed and the personal data flag changed",
    );
  });
});
