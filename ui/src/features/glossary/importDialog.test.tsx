// Import terms through the real router: who sees the action, the Choose state (folders the caller
// curates, the file input, the template links, required fields), the dry run with the file's own
// bytes and media type, the Checked state (summary, Rows with errors with names from the file,
// Rows with warnings, the footer with and without errors, Choose another file), the import with its
// toast and My proposals, a file the server cannot read, a file that changed before the import and
// any other refusal.
import { ToastProvider } from "@/components/Toast";
import { delay } from "msw";
import { renderWithApi } from "@/test/governance-hooks";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { GlossaryImport } from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import { server, http, HttpResponse } from "@/test/msw";
import { makeFolder, makeMe, renderApp, rootFolder } from "@/test/renderApp";
import { glossaryCopy } from "./copy";
import { ImportDialog, rowErrorsOf } from "./ImportDialog";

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
const ROOT_FOLDER = rootFolder.id;
const READER = ["folder:read", "glossary:read-approved", "glossary:list"];
const STEWARD = [
  ...READER,
  "glossary:read",
  "glossary:propose",
  "glossary:approve",
  "glossary:curate",
];
/** A Data steward of Acme only: curates Acme and Ledger, not Root or Globex. */
const stewardMe = makeMe({
  assignments: [
    {
      grant_id: "g-acme",
      folder_id: "acme-id",
      folder_path: "acme",
      role: "data_steward",
      via_group_id: null,
    },
  ],
  global_permissions: [],
});

function result(overrides: Partial<GlossaryImport> = {}): GlossaryImport {
  return {
    dry_run: true,
    rows: 2,
    ready: 2,
    imported: 0,
    import_id: null,
    term_ids: [],
    errors: [],
    warnings: [],
    ...overrides,
  };
}

type Sent = { dryRun: string | null; type: string | null; body: string };

function problem(status: number, slug: string, detail: string, extra = {}) {
  return HttpResponse.json(
    {
      type: `urn:dc:problem:${slug}`,
      title: "Unprocessable Content",
      status,
      detail,
      ...extra,
    },
    { status, headers: { "content-type": "application/problem+json" } },
  );
}

function renderImport({
  permissions = STEWARD,
  me = stewardMe,
  answer = (sent: Sent): Response =>
    sent.dryRun === "true"
      ? HttpResponse.json(result())
      : HttpResponse.json(
          result({ dry_run: false, imported: 2, term_ids: ["t1", "t2"] }),
          { status: 201 },
        ),
  path = "/glossary/terms",
} = {}) {
  const sent: Sent[] = [];
  const view = renderApp(path, {
    me,
    folders,
    permissions,
    handlers: [
      http.get("*/api/v1/glossary/terms", () =>
        HttpResponse.json({ items: [], next_cursor: null, letters: [] }),
      ),
      http.get("*/api/v1/glossary/my-proposals", () =>
        HttpResponse.json({ items: [], next_cursor: null }),
      ),
      http.post(
        "*/api/v1/glossary/folders/:folderId/imports",
        async ({ request, params }) => {
          expect(params.folderId).toBe("acme-id");
          const entry = {
            dryRun: new URL(request.url).searchParams.get("dry_run"),
            type: request.headers.get("content-type"),
            body: await request.text(),
          };
          sent.push(entry);
          return answer(entry);
        },
      ),
    ],
  });
  return { ...view, sent };
}

const CSV = "name,meaning\nCustomer ID,x\nOrder total,y\n";

async function openDialog() {
  const header = await screen.findByRole("heading", {
    level: 1,
    name: "Glossary",
  });
  expect(header).toBeVisible();
  await userEvent.click(
    await screen.findByRole("button", { name: "Import terms" }),
  );
  return screen.findByRole("dialog", { name: "Import terms" });
}

async function chooseAndCheck(
  dialog: HTMLElement,
  file = new File([CSV], "terms.csv", { type: "text/csv" }),
) {
  const folder = within(dialog).getByRole("combobox", { name: "Scope folder" });
  await waitFor(() => {
    expect(within(folder).getAllByRole("option").length).toBeGreaterThan(1);
  });
  await userEvent.selectOptions(folder, "acme-id");
  await userEvent.upload(
    within(dialog).getByLabelText("CSV or JSON file"),
    file,
  );
  await userEvent.click(
    within(dialog).getByRole("button", { name: "Check file" }),
  );
}

describe("Import terms action", () => {
  it("is offered to a data steward", async () => {
    renderImport();
    expect(
      await screen.findByRole("button", { name: "Import terms" }),
    ).toBeVisible();
  });

  it("is not offered without glossary:curate", async () => {
    renderImport({
      permissions: [...READER, "glossary:read", "glossary:propose"],
    });
    await screen.findByRole("link", { name: "Propose term" });
    expect(screen.queryByRole("button", { name: "Import terms" })).toBeNull();
    expect(screen.queryByRole("button", { name: "More actions" })).toBeNull();
  });

  it("sits in the More actions menu on a phone", async () => {
    renderImport();
    await screen.findByRole("button", { name: "Import terms" });
    // The phone menu is in the page, hidden from 768px by CSS.
    expect(
      screen.getByRole("button", { name: "More actions", hidden: true }),
    ).not.toBeVisible();
  });

  it("is offered on the empty terms list next to Propose term", async () => {
    renderImport();
    await screen.findByText("No terms yet");
    // The header action and the empty state's action.
    expect(
      screen.getAllByRole("button", { name: "Import terms" }),
    ).toHaveLength(2);
  });
});

describe("Choose state", () => {
  it("offers only the folders the caller curates, the file input and the templates", async () => {
    renderImport();
    const dialog = await openDialog();
    expect(
      within(dialog).getByText(
        "Every row becomes a proposal. Nothing is approved by import.",
      ),
    ).toBeVisible();
    const folder = within(dialog).getByRole("combobox", {
      name: "Scope folder",
    });
    await waitFor(() => {
      expect(
        within(folder)
          .getAllByRole("option")
          .map((option) => option.textContent),
      ).toEqual(["Choose a folder", "Acme (acme)", "Ledger (acme/ledger)"]);
    });
    expect(
      within(dialog).getByText(
        "Every imported term is proposed in this folder.",
      ),
    ).toBeVisible();
    const input = within(dialog).getByLabelText("CSV or JSON file");
    expect(input).toHaveAttribute("type", "file");
    expect(input).toHaveAttribute("accept", ".csv,.json");
    const csv = within(dialog).getByRole("link", {
      name: "Download CSV template",
    });
    expect(csv).toHaveAttribute("download", "glossary-terms-template.csv");
    const href = decodeURIComponent(csv.getAttribute("href") ?? "");
    expect(href).toMatch(/^data:text\/csv;charset=utf-8,name,meaning,/);
    // The example owner is the signed-in user, so the template checks clean.
    expect(href).toContain(",ada,");
    const json = within(dialog).getByRole("link", {
      name: "Download JSON template",
    });
    expect(json).toHaveAttribute("download", "glossary-terms-template.json");
    expect(json.getAttribute("href")).toMatch(/^data:application\/json;/);
  });

  it("asks for the folder and the file before checking", async () => {
    const { sent } = renderImport({ me: makeMe() });
    const dialog = await openDialog();
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Check file" }),
    );
    expect(
      within(dialog).getByText("Choose the folder to propose the terms in."),
    ).toBeVisible();
    expect(
      within(dialog).getByText("Choose a CSV or JSON file."),
    ).toBeVisible();
    expect(sent).toHaveLength(0);
  });

  it("preselects the one folder a caller curates", async () => {
    const teamOnly = makeMe({
      assignments: [
        {
          grant_id: "g-ledger",
          folder_id: "ledger-id",
          folder_path: "acme.ledger",
          role: "data_steward",
          via_group_id: null,
        },
      ],
      global_permissions: [],
    });
    renderImport({ me: teamOnly });
    const dialog = await openDialog();
    await waitFor(() => {
      expect(
        within(dialog).getByRole("combobox", { name: "Scope folder" }),
      ).toHaveValue("ledger-id");
    });
  });
});

describe("Checked state", () => {
  it("checks the file as a dry run, then imports it and opens My proposals", async () => {
    const { sent, router } = renderImport();
    const dialog = await openDialog();
    await chooseAndCheck(dialog);
    expect(
      await within(dialog).findByText(
        "2 rows ready · 0 rows with errors · 0 rows with warnings",
      ),
    ).toBeVisible();
    expect(sent[0]).toEqual({ dryRun: "true", type: "text/csv", body: CSV });
    expect(within(dialog).queryByRole("table")).toBeNull();
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Import 2 terms" }),
    );
    expect(
      await screen.findByText("2 terms imported as proposals"),
    ).toBeVisible();
    expect(sent[1]).toEqual({ dryRun: "false", type: "text/csv", body: CSV });
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/glossary/proposals");
    });
    expect(screen.queryByRole("dialog", { name: "Import terms" })).toBeNull();
  });

  it("sends a JSON file as JSON", async () => {
    const { sent } = renderImport();
    const dialog = await openDialog();
    const text = JSON.stringify([{ name: "Customer ID" }]);
    await chooseAndCheck(
      dialog,
      new File([text], "terms.json", { type: "application/json" }),
    );
    await within(dialog).findByText(/rows ready/);
    expect(sent[0]?.type).toBe("application/json");
    expect(sent[0]?.body).toBe(text);
  });

  it("lists the rows with errors and warnings with names from the file, and offers no import", async () => {
    const { sent } = renderImport({
      answer: () =>
        HttpResponse.json(
          result({
            ready: 0,
            errors: [
              {
                row: 1,
                field: "owner",
                problem: "No single active user or group has this name.",
              },
              {
                row: 1,
                field: null,
                problem: "The row has more cells than the header.",
              },
              {
                row: 2,
                field: "logical_type",
                problem: "Use one of: string, integer.",
              },
            ],
            warnings: [
              {
                row: 2,
                similar_term_id: "t-9",
                similar_name: "Order amount",
                folder_id: "acme-id",
              },
            ],
          }),
        ),
    });
    const dialog = await openDialog();
    await chooseAndCheck(dialog);
    expect(
      await within(dialog).findByText(
        "0 rows ready · 2 rows with errors · 1 row with warnings",
      ),
    ).toBeVisible();
    const errors = within(dialog).getByRole("table", {
      name: "Rows with errors",
    });
    const rows = within(errors).getAllByRole("row").slice(1);
    // The field is in its column and, for phones, before the problem (hidden here).
    expect(rows.map((row) => row.textContent)).toEqual([
      "1Customer IDownerownerNo single active user or group has this name.",
      "1Customer IDWhole rowWhole rowThe row has more cells than the header.",
      "2Order totallogical_typelogical_typeUse one of: string, integer.",
    ]);
    const warnings = within(dialog).getByRole("table", {
      name: "Rows with warnings",
    });
    expect(within(warnings).getAllByRole("row")[1]?.textContent).toBe(
      "2Order totalOrder amountacme",
    );
    expect(
      within(dialog).getByText(
        "Fix the 2 rows in your file, then check it again.",
      ),
    ).toBeVisible();
    expect(
      within(dialog).queryByRole("button", { name: /^Import/ }),
    ).toBeNull();
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Choose another file" }),
    );
    expect(within(dialog).getByLabelText("CSV or JSON file")).toHaveValue("");
    expect(
      within(dialog).getByRole("combobox", { name: "Scope folder" }),
    ).toHaveValue("acme-id");
    expect(within(dialog).queryByRole("table")).toBeNull();
    expect(sent).toHaveLength(1);
  });

  it("keeps warnings importable", async () => {
    renderImport({
      answer: (sent) =>
        sent.dryRun === "true"
          ? HttpResponse.json(
              result({
                warnings: [
                  {
                    row: 1,
                    similar_term_id: "t-9",
                    similar_name: "Customer number",
                    folder_id: ROOT_FOLDER,
                  },
                ],
              }),
            )
          : HttpResponse.json(result({ imported: 2 }), { status: 201 }),
    });
    const dialog = await openDialog();
    await chooseAndCheck(dialog);
    const warnings = await within(dialog).findByRole("table", {
      name: "Rows with warnings",
    });
    expect(within(warnings).getByText("Company-wide")).toBeVisible();
    expect(
      within(dialog).getByRole("button", { name: "Import 2 terms" }),
    ).toBeEnabled();
  });

  it("says what to do with a file the server cannot read", async () => {
    renderImport({
      answer: () =>
        problem(422, "import-unreadable", "Column 3 has an unknown header."),
    });
    const dialog = await openDialog();
    await chooseAndCheck(dialog);
    expect(
      await within(dialog).findByText(
        "This file could not be read. Use a UTF-8 CSV with a header row, or a JSON array. Download a template to start.",
      ),
    ).toBeVisible();
    expect(
      within(dialog).getByText("Column 3 has an unknown header."),
    ).toBeVisible();
    // Still the Choose state: another file can be chosen at once.
    expect(
      within(dialog).getByRole("button", { name: "Check file" }),
    ).toBeVisible();
  });

  it("lists the rows again when the file changed before the import", async () => {
    renderImport({
      answer: (sent) =>
        sent.dryRun === "true"
          ? HttpResponse.json(result())
          : problem(
              422,
              "import-invalid",
              "The import file has errors, so nothing was imported.",
              {
                row_errors: [
                  {
                    row: 2,
                    field: "name",
                    problem: "Duplicate name in this file.",
                  },
                ],
              },
            ),
    });
    const dialog = await openDialog();
    await chooseAndCheck(dialog);
    await userEvent.click(
      await within(dialog).findByRole("button", { name: "Import 2 terms" }),
    );
    const errors = await within(dialog).findByRole("table", {
      name: "Rows with errors",
    });
    expect(within(errors).getAllByRole("row")[1]?.textContent).toBe(
      "2Order totalnamenameDuplicate name in this file.",
    );
    expect(
      within(dialog).getByText(
        "The import file has errors, so nothing was imported.",
      ),
    ).toBeVisible();
    expect(
      within(dialog).getByText(
        "1 row ready · 1 row with errors · 0 rows with warnings",
      ),
    ).toBeVisible();
  });

  it("shows any other refusal and keeps the dialog open", async () => {
    renderImport({
      answer: () =>
        problem(413, "payload-too-large", "The file is larger than 1 MiB."),
    });
    const dialog = await openDialog();
    await chooseAndCheck(dialog);
    expect(
      await within(dialog).findByText("The file is larger than 1 MiB."),
    ).toBeVisible();
    expect(screen.getByRole("dialog", { name: "Import terms" })).toBeVisible();
  });
});

describe("rowErrorsOf", () => {
  it("reads only well-formed rows of an import-invalid problem", () => {
    expect(
      rowErrorsOf({
        kind: "problem",
        status: 422,
        slug: "import-invalid",
        title: "x",
        detail: null,
        errors: [],
        requestId: null,
        extensions: {
          row_errors: [
            { row: 1, field: "name", problem: "Bad." },
            { row: 0, field: "name", problem: "Bad." },
            { row: 2, field: 5, problem: "Whole." },
            { row: 3, problem: "" },
            "x",
          ],
        },
      }),
    ).toEqual([
      { row: 1, field: "name", problem: "Bad." },
      { row: 2, field: null, problem: "Whole." },
    ]);
    expect(
      rowErrorsOf({ kind: "network", status: 0, requestId: null }),
    ).toBeNull();
  });
});

describe("Import terms, other paths", () => {
  const FILE = "CSV or JSON file";

  function csvFile() {
    return new File([CSV], "terms.csv", { type: "text/csv" });
  }

  async function close(dialog: HTMLElement) {
    await userEvent.click(
      within(dialog).getByRole("button", {
        name: glossaryCopy.importTerms.close,
      }),
    );
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
  }

  it("closes from the Choose state without sending anything", async () => {
    const { sent } = renderImport();
    await close(await openDialog());
    expect(sent).toHaveLength(0);
  });

  it("closes from a clean check and from a check with errors", async () => {
    let errors = false;
    const { sent } = renderImport({
      answer: () =>
        HttpResponse.json(
          result(
            errors
              ? {
                  ready: 0,
                  errors: [{ row: 9, field: "name", problem: "Missing." }],
                  warnings: [
                    {
                      row: 9,
                      similar_term_id: "t-9",
                      similar_name: "Order amount",
                      folder_id: "acme-id",
                    },
                  ],
                }
              : {},
          ),
        ),
    });
    let dialog = await openDialog();
    await chooseAndCheck(dialog);
    await within(dialog).findByRole("button", { name: "Import 2 terms" });
    await close(dialog);
    errors = true;
    // The empty list offers the action a second time; the header's button comes first.
    await userEvent.click(
      screen.getAllByRole("button", { name: "Import terms" })[0] as HTMLElement,
    );
    dialog = await screen.findByRole("dialog", { name: "Import terms" });
    await chooseAndCheck(dialog);
    // A row the file does not hold has no term name.
    const table = await within(dialog).findByRole("table", {
      name: "Rows with errors",
    });
    expect(within(table).getAllByRole("row")[1]?.textContent).toBe(
      "9namenameMissing.",
    );
    const warnings = within(dialog).getByRole("table", {
      name: "Rows with warnings",
    });
    expect(within(warnings).getAllByRole("row")[1]?.textContent).toBe(
      "9Order amountacme",
    );
    await close(dialog);
    expect(sent.map((entry) => entry.dryRun)).toEqual(["true", "true"]);
  });

  it("says when the browser cannot read the file, until another is chosen", async () => {
    const { sent } = renderImport();
    const dialog = await openDialog();
    const file = csvFile();
    vi.spyOn(file, "arrayBuffer").mockRejectedValue(new Error("moved"));
    await chooseAndCheck(dialog, file);
    const message = glossaryCopy.importTerms.unreadable;
    expect(await within(dialog).findByText(message)).toBeVisible();
    expect(sent).toHaveLength(0);
    fireEvent.change(within(dialog).getByLabelText(FILE), {
      target: { files: [] },
    });
    expect(within(dialog).queryByText(message)).toBeNull();
  });

  it("clears the field errors as the folder and file are given", async () => {
    renderImport({ me: makeMe() });
    const dialog = await openDialog();
    const folder = within(dialog).getByRole("combobox", {
      name: "Scope folder",
    });
    const check = within(dialog).getByRole("button", { name: "Check file" });
    await within(folder).findByRole("option", { name: /Acme/ });
    await userEvent.click(check);
    await userEvent.selectOptions(folder, "acme-id");
    expect(
      within(dialog).queryByText(glossaryCopy.importTerms.folderRequired),
    ).toBeNull();
    await userEvent.upload(within(dialog).getByLabelText(FILE), csvFile());
    expect(
      within(dialog).queryByText(glossaryCopy.importTerms.fileRequired),
    ).toBeNull();
    await userEvent.selectOptions(folder, "");
    await userEvent.click(check);
    expect(
      within(dialog).getByText(glossaryCopy.importTerms.folderRequired),
    ).toBeVisible();
  });

  it("preselects the Scope filter's folder", async () => {
    renderImport({ path: "/glossary/terms?folder=ledger-id" });
    const dialog = await openDialog();
    await waitFor(() => {
      expect(
        within(dialog).getByRole("combobox", { name: "Scope folder" }),
      ).toHaveValue("ledger-id");
    });
  });

  it.each([
    { preferred_username: "ada@example.com", owner: ",ada@example.com," },
    { preferred_username: null, owner: null },
  ])(
    "builds the template for an account without a username ($preferred_username)",
    async ({ preferred_username, owner }) => {
      renderImport({
        me: makeMe({ ...stewardMe, username: null, preferred_username }),
      });
      const dialog = await openDialog();
      const href = decodeURIComponent(
        within(dialog)
          .getByRole("link", { name: "Download CSV template" })
          .getAttribute("href") ?? "",
      );
      if (owner) expect(href).toContain(owner);
      else expect(href).not.toContain(",ada,");
    },
  );

  it("stays open while the check runs, and closes with Escape afterwards", async () => {
    let release: () => void = () => undefined;
    const wait = new Promise<void>((resolve) => {
      release = resolve;
    });
    renderImport({
      answer: () =>
        wait.then(() => HttpResponse.json(result())) as unknown as Response,
    });
    const dialog = await openDialog();
    await chooseAndCheck(dialog);
    await userEvent.keyboard("{Escape}");
    expect(screen.getByRole("dialog")).toBeVisible();
    release();
    await within(dialog).findByRole("button", { name: "Import 2 terms" });
    await userEvent.keyboard("{Escape}");
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
  });

  it("keeps the unreadable message without a detail, and the checked rows on another refusal", async () => {
    renderImport({
      answer: (entry) =>
        entry.dryRun === "true"
          ? HttpResponse.json(result())
          : problem(413, "payload-too-large", "The file is larger than 1 MiB."),
    });
    const dialog = await openDialog();
    await chooseAndCheck(dialog);
    await userEvent.click(
      await within(dialog).findByRole("button", { name: "Import 2 terms" }),
    );
    expect(
      await within(dialog).findByText("The file is larger than 1 MiB."),
    ).toBeVisible();
    expect(
      within(dialog).getByRole("button", { name: "Import 2 terms" }),
    ).toBeEnabled();
  });

  it("shows the unreadable heading alone when the server gives no detail", async () => {
    renderImport({
      answer: () =>
        HttpResponse.json(
          {
            type: "urn:dc:problem:import-unreadable",
            title: "Unprocessable Content",
            status: 422,
          },
          {
            status: 422,
            headers: { "content-type": "application/problem+json" },
          },
        ),
    });
    const dialog = await openDialog();
    await chooseAndCheck(dialog);
    const title = await within(dialog).findByText(
      glossaryCopy.importTerms.unreadable,
    );
    expect(title.parentElement?.querySelector("p p")).toBeNull();
  });
});

describe("rowErrorsOf guard", () => {
  it("reads nothing when row_errors is not a list", () => {
    expect(
      rowErrorsOf({
        kind: "problem",
        status: 422,
        slug: "import-invalid",
        title: "x",
        detail: null,
        errors: [],
        requestId: null,
        extensions: { row_errors: "boom" },
      }),
    ).toBeNull();
  });
});

describe("import dialog before the caller is known", () => {
  it("opens with no folder preselected", async () => {
    server.use(
      http.get("*/api/v1/identity/me", async () => {
        await delay("infinite");
        return HttpResponse.json(stewardMe);
      }),
      http.get("*/api/v1/identity/folders", () =>
        HttpResponse.json({ items: [acme], next_cursor: null }),
      ),
    );
    renderWithApi(
      <ToastProvider>
        <ImportDialog open onOpenChange={() => {}} />
      </ToastProvider>,
    );
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).queryByText("Acme")).toBeNull();
  });
});
