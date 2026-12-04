// Upload a candidate source through the real router: who sees "Upload source", the folders the
// caller curates, the dry run that runs when a file is chosen (the file's own bytes, its media
// type, dry_run=true), the summary and the Rows with errors table, Upload only after a clean
// check (dry_run=false, a notice, the dialog closes), the browser-side size cap, and API refusals
// through ProblemAlert.
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { GlossaryCandidateSource } from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import { http, HttpResponse } from "@/test/msw";
import { makeFolder, makeMe, renderApp, rootFolder } from "@/test/renderApp";
import { MAX_SOURCE_BYTES, sourceMediaType } from "./CandidateSourceDialog";
import { glossaryCopy } from "./copy";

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
const globex = makeFolder({
  id: "globex-id",
  slug: "globex",
  display_name: "Globex",
  path: "globex",
});
const folders = [rootFolder, acme, globex];
const READER = ["folder:read", "glossary:read-approved", "glossary:list"];
const STEWARD = [...READER, "glossary:read", "glossary:curate"];
/** A Data steward of Acme only: curates Acme, not Root or Globex. */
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

function result(
  overrides: Partial<GlossaryCandidateSource> = {},
): GlossaryCandidateSource {
  return {
    dry_run: true,
    rows: 3,
    ready: 3,
    added: 0,
    upload_id: null,
    errors: [],
    ...overrides,
  };
}

type Sent = { dryRun: string | null; type: string | null; body: string };

function problem(status: number, slug: string, detail: string, extra = {}) {
  return HttpResponse.json(
    {
      type: `urn:dc:problem:${slug}`,
      title: "Refused",
      status,
      detail,
      ...extra,
    },
    { status, headers: { "content-type": "application/problem+json" } },
  );
}

function renderUpload({
  permissions = STEWARD,
  me = stewardMe,
  answer = (sent: Sent): Response =>
    sent.dryRun === "true"
      ? HttpResponse.json(result())
      : HttpResponse.json(
          result({ dry_run: false, added: 3, upload_id: "u-1" }),
          { status: 201 },
        ),
} = {}) {
  const sent: Sent[] = [];
  const view = renderApp("/glossary/candidates", {
    me,
    folders,
    permissions,
    handlers: [
      http.get("*/api/v1/glossary/review-queue/summary", () =>
        HttpResponse.json({ pending: 0 }),
      ),
      http.get("*/api/v1/glossary/candidates", () =>
        HttpResponse.json({ items: [], next_cursor: null }),
      ),
      http.post(
        "*/api/v1/glossary/folders/:folderId/candidate-sources",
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

const CSV = "table,column,type\ncrm.accounts,cust_id,text\n";

async function openDialog() {
  await userEvent.click(
    await screen.findByRole("button", { name: "Upload source" }),
  );
  return screen.findByRole("dialog", { name: "Upload candidate source" });
}

async function choose(
  dialog: HTMLElement,
  file = new File([CSV], "columns.csv", { type: "text/csv" }),
) {
  const folder = within(dialog).getByRole("combobox", { name: "Folder" });
  // Acme is the one folder the steward curates, so it is preselected.
  await waitFor(() => {
    expect(folder).toHaveValue("acme-id");
  });
  await userEvent.upload(
    within(dialog).getByLabelText("Catalog export, CSV or JSON file"),
    file,
  );
}

describe("sourceMediaType", () => {
  it("sends .json as JSON and anything else as CSV", () => {
    expect(sourceMediaType(new File(["[]"], "catalog.JSON"))).toBe(
      "application/json",
    );
    expect(
      sourceMediaType(new File(["{}"], "x", { type: "application/json" })),
    ).toBe("application/json");
    expect(sourceMediaType(new File([CSV], "columns.csv"))).toBe("text/csv");
  });
});

describe("Upload candidate source", () => {
  it("is offered only to callers who curate the glossary", async () => {
    renderUpload();
    expect(
      await screen.findByRole("button", { name: "Upload source" }),
    ).toBeVisible();
  });

  it("is not offered without glossary:curate", async () => {
    renderUpload({ permissions: [...READER, "glossary:read"] });
    await screen.findByText("No open candidates");
    expect(screen.queryByRole("button", { name: "Upload source" })).toBeNull();
  });

  it("offers only folders the caller curates", async () => {
    renderUpload();
    const dialog = await openDialog();
    const folder = within(dialog).getByRole("combobox", { name: "Folder" });
    await waitFor(() => {
      expect(
        within(folder).getByRole("option", { name: /acme/i }),
      ).toBeTruthy();
    });
    expect(
      within(folder).queryByRole("option", { name: /globex/i }),
    ).toBeNull();
  });

  it("checks the chosen file as a dry run and uploads after a clean check", async () => {
    const { sent } = renderUpload();
    const dialog = await openDialog();
    await choose(dialog);
    expect(
      await within(dialog).findByText("3 rows · 3 ready · 0 rows with errors"),
    ).toBeVisible();
    expect(sent).toEqual([{ dryRun: "true", type: "text/csv", body: CSV }]);
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Upload" }),
    );
    expect(await screen.findByText("Source uploaded")).toBeVisible();
    expect(
      screen.getByText(
        "Candidates from it appear after the next detection pass.",
      ),
    ).toBeVisible();
    await waitFor(() => {
      expect(
        screen.queryByRole("dialog", { name: "Upload candidate source" }),
      ).toBeNull();
    });
    expect(sent[1]).toEqual({ dryRun: "false", type: "text/csv", body: CSV });
  });

  it("sends a JSON catalog export as JSON", async () => {
    const { sent } = renderUpload();
    const dialog = await openDialog();
    await choose(
      dialog,
      new File(['{"format":"contractum-catalog"}'], "catalog.json"),
    );
    await within(dialog).findByText("3 rows · 3 ready · 0 rows with errors");
    expect(sent[0]?.type).toBe("application/json");
  });

  it("lists row errors and offers no upload", async () => {
    const { sent } = renderUpload({
      answer: () =>
        HttpResponse.json(
          result({
            ready: 2,
            errors: [
              {
                row: 2,
                field: "column",
                problem: "A cell may not start with =, +, -, @, a tab or a CR.",
              },
              { row: 3, field: null, problem: "The row is empty." },
            ],
          }),
        ),
    });
    const dialog = await openDialog();
    await choose(dialog);
    expect(
      await within(dialog).findByText("3 rows · 2 ready · 2 rows with errors"),
    ).toBeVisible();
    const table = within(dialog).getByRole("table", {
      name: "Rows with errors",
    });
    expect(
      within(table).getByText(
        "A cell may not start with =, +, -, @, a tab or a CR.",
      ),
    ).toBeVisible();
    expect(within(table).getAllByText("Whole row").length).toBeGreaterThan(0);
    expect(within(dialog).queryByRole("button", { name: "Upload" })).toBeNull();
    expect(
      within(dialog).getByText(
        "Fix the 2 rows in your file, then check it again.",
      ),
    ).toBeVisible();
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Choose another file" }),
    );
    expect(
      within(dialog).getByLabelText("Catalog export, CSV or JSON file"),
    ).toBeVisible();
    expect(sent).toHaveLength(1);
  });

  it("refuses a file above the limit before sending it", async () => {
    const { sent } = renderUpload();
    const dialog = await openDialog();
    const big = new File(["x"], "big.csv", { type: "text/csv" });
    Object.defineProperty(big, "size", { value: MAX_SOURCE_BYTES + 1 });
    await choose(dialog, big);
    expect(
      await within(dialog).findByText(
        "This file is larger than 1 MiB, the upload limit. Split it into smaller files.",
      ),
    ).toBeVisible();
    expect(sent).toHaveLength(0);
  });

  it("shows a refusal from the API through ProblemAlert", async () => {
    renderUpload({
      answer: () =>
        problem(
          413,
          "payload-too-large",
          "The file exceeds the 1048576-byte limit.",
        ),
    });
    const dialog = await openDialog();
    await choose(dialog);
    expect(
      await within(dialog).findByText(
        "The file exceeds the 1048576-byte limit.",
      ),
    ).toBeVisible();
    expect(within(dialog).queryByRole("button", { name: "Upload" })).toBeNull();
  });

  it("explains an unreadable file", async () => {
    renderUpload({
      answer: () =>
        problem(422, "import-unreadable", "The file is not valid UTF-8."),
    });
    const dialog = await openDialog();
    await choose(dialog);
    expect(
      await within(dialog).findByText("The file is not valid UTF-8."),
    ).toBeVisible();
  });

  it("shows the rows again when the upload finds errors", async () => {
    renderUpload({
      answer: (sent) =>
        sent.dryRun === "true"
          ? HttpResponse.json(result())
          : problem(422, "import-invalid", "The file has errors.", {
              row_errors: [
                { row: 2, field: "type", problem: "Type is too long." },
              ],
            }),
    });
    const dialog = await openDialog();
    await choose(dialog);
    await userEvent.click(
      await within(dialog).findByRole("button", { name: "Upload" }),
    );
    expect(await within(dialog).findByText("Type is too long.")).toBeVisible();
    expect(within(dialog).queryByRole("button", { name: "Upload" })).toBeNull();
  });
});

describe("Upload candidate source, other outcomes", () => {
  const FILE = "Catalog export, CSV or JSON file";

  function csvFile() {
    return new File([CSV], "columns.csv", { type: "text/csv" });
  }

  it("says when the browser cannot read the file, and sends nothing", async () => {
    const { sent } = renderUpload();
    const dialog = await openDialog();
    const file = csvFile();
    vi.spyOn(file, "arrayBuffer").mockRejectedValue(new Error("moved"));
    await choose(dialog, file);
    expect(
      await within(dialog).findByText(glossaryCopy.candidateSource.unreadable),
    ).toBeVisible();
    expect(sent).toHaveLength(0);
  });

  it("asks for the folder first, then checks the file once one is chosen", async () => {
    const { sent } = renderUpload({ me: makeMe() });
    const dialog = await openDialog();
    await userEvent.upload(within(dialog).getByLabelText(FILE), csvFile());
    expect(
      within(dialog).getByText(glossaryCopy.candidateSource.folderRequired),
    ).toBeVisible();
    expect(sent).toHaveLength(0);
    const folder = within(dialog).getByRole("combobox", { name: "Folder" });
    await within(folder).findByRole("option", { name: /acme/i });
    await userEvent.selectOptions(folder, "acme-id");
    await within(dialog).findByText("3 rows · 3 ready · 0 rows with errors");
    expect(sent).toEqual([{ dryRun: "true", type: "text/csv", body: CSV }]);
  });

  it("asks for a file when the form is submitted without one", async () => {
    const { sent } = renderUpload({ me: makeMe() });
    const dialog = await openDialog();
    const form = within(dialog).getByLabelText(FILE).closest("form");
    if (form === null) throw new Error("no form");
    fireEvent.submit(form);
    expect(
      within(dialog).getByText(glossaryCopy.candidateSource.fileRequired),
    ).toBeVisible();
    // Taking the file away again checks nothing.
    fireEvent.change(within(dialog).getByLabelText(FILE), {
      target: { files: [] },
    });
    const folder = within(dialog).getByRole("combobox", { name: "Folder" });
    await within(folder).findByRole("option", { name: /acme/i });
    await userEvent.selectOptions(folder, "acme-id");
    await userEvent.selectOptions(folder, "");
    expect(sent).toHaveLength(0);
  });

  it("offers no upload when no row is ready", async () => {
    renderUpload({
      answer: () => HttpResponse.json(result({ rows: 0, ready: 0 })),
    });
    const dialog = await openDialog();
    await choose(dialog);
    expect(
      await within(dialog).findByText(
        glossaryCopy.candidateSource.nothingReady,
      ),
    ).toBeVisible();
    expect(within(dialog).queryByRole("button", { name: "Upload" })).toBeNull();
    await userEvent.click(
      within(dialog).getByRole("button", {
        name: glossaryCopy.candidateSource.close,
      }),
    );
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
  });

  it("stays open while the check runs, and closes with Escape afterwards", async () => {
    let release: () => void = () => undefined;
    const wait = new Promise<void>((resolve) => {
      release = resolve;
    });
    renderUpload({
      answer: () =>
        wait.then(() => HttpResponse.json(result())) as unknown as Response,
    });
    const dialog = await openDialog();
    await choose(dialog);
    expect(
      await within(dialog).findByText(glossaryCopy.candidateSource.checking),
    ).toBeVisible();
    await userEvent.keyboard("{Escape}");
    expect(screen.getByRole("dialog")).toBeVisible();
    release();
    await within(dialog).findByText("3 rows · 3 ready · 0 rows with errors");
    await userEvent.keyboard("{Escape}");
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
  });

  it("keeps the checked result when the upload is refused without rows", async () => {
    renderUpload({
      answer: (entry) =>
        entry.dryRun === "true"
          ? HttpResponse.json(result())
          : problem(422, "import-invalid", "The file has errors."),
    });
    const dialog = await openDialog();
    await choose(dialog);
    await userEvent.click(
      await within(dialog).findByRole("button", { name: "Upload" }),
    );
    expect(
      await within(dialog).findByText("The file has errors."),
    ).toBeVisible();
    expect(
      within(dialog).getByRole("button", { name: "Upload" }),
    ).toBeEnabled();
  });
});
