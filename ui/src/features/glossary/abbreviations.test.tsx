// The Abbreviations tab through the real router: the tab for every reader, the built-in and
// Organization rows with their source, the Organization select only with more than one
// Organization (the description names a single one), the search in the URL, read-only rows for
// readers, Add abbreviation with its checks, the 409 on the field and the toast, and the remove
// confirmation naming the Organization.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { GlossaryAbbreviation } from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import { http, HttpResponse } from "@/test/msw";
import { makeFolder, makeMe, renderApp, rootFolder } from "@/test/renderApp";
import { abbreviationErrors } from "./AddAbbreviationDialog";
import {
  selectedOrganization,
  validateAbbreviationSearch,
} from "./AbbreviationsPage";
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
const READER = ["folder:read", "glossary:read-approved", "glossary:list"];
const STEWARD = [...READER, "glossary:read", "glossary:curate"];

function builtin(abbr: string, expansion: string): GlossaryAbbreviation {
  return {
    id: null,
    abbr,
    expansion,
    source: "builtin",
    organization_id: null,
    added_by: null,
    added_at: null,
  };
}

function own(
  abbr: string,
  expansion: string,
  org = "acme-id",
): GlossaryAbbreviation {
  return {
    id: `id-${abbr}`,
    abbr,
    expansion,
    source: "organization",
    organization_id: org,
    added_by: "local:ada",
    added_at: "2026-11-30T10:00:00Z",
  };
}

type Calls = {
  lists: URLSearchParams[];
  added: unknown[];
  removed: string[];
};

function renderAbbreviations({
  path = "/glossary/abbreviations",
  folders = [rootFolder, acme, globex],
  permissions = STEWARD,
  me = makeMe(),
  rows = [
    builtin("amt", "amount"),
    own("rmt", "remittance"),
    builtin("qty", "quantity"),
  ],
  add = (): Response | undefined => undefined,
}: {
  path?: string;
  folders?: ReturnType<typeof makeFolder>[];
  permissions?: string[];
  me?: ReturnType<typeof makeMe>;
  rows?: GlossaryAbbreviation[];
  add?: () => Response | undefined;
} = {}) {
  const calls: Calls = { lists: [], added: [], removed: [] };
  const view = renderApp(path, {
    me,
    folders,
    permissions,
    handlers: [
      http.get("*/api/v1/glossary/abbreviations", ({ request }) => {
        const params = new URL(request.url).searchParams;
        calls.lists.push(params);
        const q = params.get("q") ?? "";
        return HttpResponse.json({
          items: rows.filter(
            (row) => row.abbr.includes(q) || row.expansion.includes(q),
          ),
          next_cursor: null,
        });
      }),
      http.post(
        "*/api/v1/glossary/organizations/:org/abbreviations",
        async ({ request, params }) => {
          expect(params.org).toBe("acme-id");
          const body = (await request.json()) as {
            abbr: string;
            expansion: string;
          };
          calls.added.push(body);
          return (
            add() ??
            HttpResponse.json(own(body.abbr, body.expansion), { status: 201 })
          );
        },
      ),
      http.delete(
        "*/api/v1/glossary/organizations/:org/abbreviations/:id",
        ({ params }) => {
          calls.removed.push(String(params.id));
          return new HttpResponse(null, { status: 204 });
        },
      ),
    ],
  });
  return { ...view, calls };
}

async function table() {
  return screen.findByRole("table", { name: "Abbreviations" });
}

describe("Abbreviations list", () => {
  it("lists the built-in and Organization rows with their source and author", async () => {
    renderAbbreviations();
    const rows = within(await table())
      .getAllByRole("row")
      .slice(1);
    // The word and the source are in their columns and, for phones, under the abbreviation
    // (hidden here).
    expect(rows.map((row) => row.textContent)).toEqual([
      "amtamountBuilt-inamountBuilt-in",
      expect.stringMatching(/^rmtremittanceAcmeremittanceAcme/),
      "qtyquantityBuilt-inquantityBuilt-in",
    ]);
    const rmt = rows[1] as HTMLElement;
    expect(within(rmt).getByRole("rowheader")).toHaveTextContent(/^rmt/);
    expect(within(rmt).getByTitle("local:ada")).toBeVisible();
  });

  it("asks for the selected Organization and offers the select with two Organizations", async () => {
    const { calls } = renderAbbreviations();
    await table();
    const org = screen.getByRole("combobox", { name: "Organization" });
    expect(org).toHaveValue("acme-id");
    expect(
      within(org)
        .getAllByRole("option")
        .map((option) => option.textContent),
    ).toEqual(["Acme", "Globex"]);
    expect(calls.lists.at(-1)?.get("organization_id")).toBe("acme-id");
    expect(
      screen.getByText(
        "Search and matching expand these short forms, for example cust to customer. Each Organization can add its own.",
      ),
    ).toBeVisible();
  });

  it("switches the Organization through the URL", async () => {
    const { router, calls } = renderAbbreviations();
    await table();
    await userEvent.selectOptions(
      screen.getByRole("combobox", { name: "Organization" }),
      "globex-id",
    );
    await waitFor(() => {
      expect(router.state.location.search).toMatchObject({ org: "globex-id" });
    });
    await waitFor(() => {
      expect(calls.lists.at(-1)?.get("organization_id")).toBe("globex-id");
    });
  });

  it("names a single Organization in the description instead of a select", async () => {
    renderAbbreviations({ folders: [rootFolder, acme] });
    await table();
    expect(screen.queryByRole("combobox", { name: "Organization" })).toBeNull();
    expect(
      screen.getByText(/You see the built-in list and the list of Acme\.$/),
    ).toBeVisible();
  });

  it("searches through ?q= and offers Clear search when nothing matches", async () => {
    const { router, calls } = renderAbbreviations();
    await table();
    await userEvent.type(
      screen.getByRole("searchbox", { name: "Search abbreviations" }),
      "zz",
    );
    await waitFor(() => {
      expect(router.state.location.search).toMatchObject({ q: "zz" });
    });
    expect(await screen.findByText("No abbreviations match")).toBeVisible();
    expect(calls.lists.at(-1)?.get("q")).toBe("zz");
    await userEvent.click(screen.getByRole("button", { name: "Clear search" }));
    await table();
    expect(
      screen.getByRole("searchbox", { name: "Search abbreviations" }),
    ).toHaveValue("");
  });

  it("reads ?q= from a shared link", async () => {
    const { calls } = renderAbbreviations({
      path: "/glossary/abbreviations?q=rm",
    });
    const rows = within(await table())
      .getAllByRole("row")
      .slice(1);
    expect(rows).toHaveLength(1);
    expect(calls.lists.at(-1)?.get("q")).toBe("rm");
  });

  it("keeps every row read-only for a reader", async () => {
    renderAbbreviations({ permissions: READER });
    await table();
    expect(screen.queryByRole("columnheader", { name: "Actions" })).toBeNull();
    expect(
      screen.queryByRole("button", { name: /^Remove abbreviation/ }),
    ).toBeNull();
    expect(
      screen.queryByRole("button", { name: "Add abbreviation" }),
    ).toBeNull();
  });

  it("names an Organization the caller cannot see in the folder list as Organization", async () => {
    renderAbbreviations({
      folders: [rootFolder],
      permissions: READER,
      rows: [own("rmt", "remittance")],
    });
    const rows = within(await table())
      .getAllByRole("row")
      .slice(1);
    expect(rows[0]).toHaveTextContent(/^rmtremittanceOrganization/);
    expect(
      within(rows[0] as HTMLElement).getAllByText("Organization"),
    ).toHaveLength(2);
    expect(screen.queryByRole("combobox", { name: "Organization" })).toBeNull();
  });

  it("shows the tab to an editor without term actions or curation", async () => {
    const { queryClient } = renderAbbreviations({
      permissions: [...READER, "glossary:read", "glossary:propose"],
    });
    const tabs = await screen.findByRole("navigation", {
      name: "Glossary sections",
    });
    await table();
    // Every access answer is in, so an action the editor may use would show by now.
    await waitFor(() => {
      expect(queryClient.isFetching()).toBe(0);
    });
    expect(
      within(tabs).getByRole("link", { name: "Abbreviations" }),
    ).toHaveAttribute("aria-current", "page");
    expect(screen.queryByRole("button", { name: "Import terms" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Propose term" })).toBeNull();
  });

  it("offers remove only on the selected Organization's rows", async () => {
    renderAbbreviations();
    const rows = within(await table())
      .getAllByRole("row")
      .slice(1);
    expect(within(rows[0] as HTMLElement).queryByRole("button")).toBeNull();
    expect(
      within(rows[1] as HTMLElement).getByRole("button", {
        name: "Remove abbreviation rmt",
      }),
    ).toBeVisible();
  });

  it("starts with the Organization a data steward curates", async () => {
    const steward = makeMe({
      assignments: [
        {
          grant_id: "g-globex",
          folder_id: "globex-id",
          folder_path: "globex",
          role: "data_steward",
          via_group_id: null,
        },
      ],
      global_permissions: [],
    });
    renderAbbreviations({ me: steward });
    await table();
    expect(screen.getByRole("combobox", { name: "Organization" })).toHaveValue(
      "globex-id",
    );
  });

  it("shows a failed list with Retry loading", async () => {
    renderApp("/glossary/abbreviations", {
      folders: [rootFolder, acme],
      permissions: READER,
      handlers: [
        http.get("*/api/v1/glossary/abbreviations", () =>
          HttpResponse.json(
            { type: "about:blank", title: "Service unavailable", status: 503 },
            {
              status: 503,
              headers: { "content-type": "application/problem+json" },
            },
          ),
        ),
      ],
    });
    expect(
      await screen.findByRole("button", { name: "Retry loading" }),
    ).toBeVisible();
  });
});

describe("Add abbreviation", () => {
  async function openAdd() {
    await table();
    await userEvent.click(
      screen.getByRole("button", { name: "Add abbreviation" }),
    );
    return screen.findByRole("dialog", { name: "Add abbreviation" });
  }

  it("adds a short form to the selected Organization and toasts", async () => {
    const { calls } = renderAbbreviations();
    const dialog = await openAdd();
    expect(
      within(dialog).getByText("It applies to the terms of Acme."),
    ).toBeVisible();
    expect(
      within(dialog).getByText(
        "As it appears in column names, for example amt.",
      ),
    ).toBeVisible();
    expect(
      within(dialog).getByText("The full word, for example amount."),
    ).toBeVisible();
    await userEvent.type(within(dialog).getByLabelText("Abbreviation"), "stl");
    await userEvent.type(
      within(dialog).getByLabelText("Stands for"),
      "settlement",
    );
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Add abbreviation" }),
    );
    expect(await screen.findByText("Abbreviation added")).toBeVisible();
    expect(calls.added).toEqual([{ abbr: "stl", expansion: "settlement" }]);
    await waitFor(() => {
      expect(
        screen.queryByRole("dialog", { name: "Add abbreviation" }),
      ).toBeNull();
    });
  });

  it("checks both fields before sending", async () => {
    const { calls } = renderAbbreviations();
    const dialog = await openAdd();
    await userEvent.type(within(dialog).getByLabelText("Abbreviation"), "Amt!");
    await userEvent.type(
      within(dialog).getByLabelText("Stands for"),
      "two words",
    );
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Add abbreviation" }),
    );
    expect(
      within(dialog).getByText(
        "Use 1 to 12 lowercase letters or digits, for example amt.",
      ),
    ).toBeVisible();
    expect(
      within(dialog).getByText(
        "Use one word of letters or digits, for example amount.",
      ),
    ).toBeVisible();
    expect(within(dialog).getByLabelText("Abbreviation")).toHaveFocus();
    expect(calls.added).toHaveLength(0);
  });

  it("shows a taken short form on the Abbreviation field", async () => {
    renderAbbreviations({
      add: () =>
        HttpResponse.json(
          {
            type: "urn:dc:problem:abbreviation-exists",
            title: "Conflict",
            status: 409,
            detail: "The abbreviation is already in the built-in list.",
          },
          {
            status: 409,
            headers: { "content-type": "application/problem+json" },
          },
        ),
    });
    const dialog = await openAdd();
    await userEvent.type(within(dialog).getByLabelText("Abbreviation"), "amt");
    await userEvent.type(within(dialog).getByLabelText("Stands for"), "amount");
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Add abbreviation" }),
    );
    expect(
      await within(dialog).findByText(
        "This abbreviation is already in the built-in list or in this Organization's list.",
      ),
    ).toBeVisible();
    expect(
      screen.getByRole("dialog", { name: "Add abbreviation" }),
    ).toBeVisible();
  });

  it("maps a refused field to the dialog's words and keeps other refusals in an alert", async () => {
    let answer = 0;
    renderAbbreviations({
      add: () => {
        answer += 1;
        return answer === 1
          ? HttpResponse.json(
              {
                type: "urn:dc:problem:validation-error",
                title: "Unprocessable Content",
                status: 422,
                errors: [{ pointer: "/body/expansion", detail: "Value error" }],
              },
              {
                status: 422,
                headers: { "content-type": "application/problem+json" },
              },
            )
          : HttpResponse.json(
              {
                type: "urn:dc:problem:folder-archived",
                title: "Conflict",
                status: 409,
                detail: "The folder is archived.",
              },
              {
                status: 409,
                headers: { "content-type": "application/problem+json" },
              },
            );
      },
    });
    const dialog = await openAdd();
    await userEvent.type(within(dialog).getByLabelText("Abbreviation"), "stl");
    await userEvent.type(
      within(dialog).getByLabelText("Stands for"),
      "settlement",
    );
    const submit = within(dialog).getByRole("button", {
      name: "Add abbreviation",
    });
    await userEvent.click(submit);
    expect(
      await within(dialog).findByText(
        "Use one word of letters or digits, for example amount.",
      ),
    ).toBeVisible();
    await userEvent.click(submit);
    expect(
      await within(dialog).findByText("The folder is archived."),
    ).toBeVisible();
  });
});

describe("Remove abbreviation", () => {
  it("asks first, names the Organization, then removes the row", async () => {
    const { calls } = renderAbbreviations();
    await table();
    await userEvent.click(
      screen.getByRole("button", { name: "Remove abbreviation rmt" }),
    );
    const confirm = await screen.findByRole("alertdialog", {
      name: "Remove abbreviation “rmt”?",
    });
    expect(
      within(confirm).getByText(
        "Search and matching in Acme stop reading rmt as remittance.",
      ),
    ).toBeVisible();
    expect(
      within(confirm).getByRole("button", { name: "Keep abbreviation" }),
    ).toHaveFocus();
    await userEvent.click(
      within(confirm).getByRole("button", { name: "Remove abbreviation" }),
    );
    await waitFor(() => {
      expect(screen.queryByRole("alertdialog")).toBeNull();
    });
    expect(calls.removed).toEqual(["id-rmt"]);
  });

  it("keeps the abbreviation when the caller changes their mind", async () => {
    const { calls } = renderAbbreviations();
    await table();
    await userEvent.click(
      screen.getByRole("button", { name: "Remove abbreviation rmt" }),
    );
    const confirm = await screen.findByRole("alertdialog");
    await userEvent.click(
      within(confirm).getByRole("button", { name: "Keep abbreviation" }),
    );
    await waitFor(() => {
      expect(screen.queryByRole("alertdialog")).toBeNull();
    });
    expect(calls.removed).toEqual([]);
  });
});

describe("helpers", () => {
  it("validates the search params", () => {
    expect(validateAbbreviationSearch({ org: "acme-id", q: "  amt " })).toEqual(
      {
        org: "acme-id",
        q: "amt",
      },
    );
    expect(validateAbbreviationSearch({ org: 5, q: "   " })).toEqual({
      org: undefined,
      q: undefined,
    });
    expect(validateAbbreviationSearch({ q: "x".repeat(100) }).q).toHaveLength(
      64,
    );
  });

  it("picks the requested, then a curated, then the first Organization", () => {
    const orgs = [acme, globex];
    expect(selectedOrganization(orgs, new Set(), "globex-id")).toBe(globex);
    expect(selectedOrganization(orgs, new Set(["globex-id"]), "nope")).toBe(
      globex,
    );
    expect(selectedOrganization(orgs, new Set(), undefined)).toBe(acme);
    expect(selectedOrganization([], new Set(), undefined)).toBeNull();
  });

  it("checks the abbreviation and the word", () => {
    expect(abbreviationErrors("amt", "amount")).toEqual({});
    expect(abbreviationErrors("a".repeat(13), "x")).toHaveProperty("abbr");
    expect(abbreviationErrors("amt", "")).toHaveProperty("expansion");
    expect(abbreviationErrors("amt", "Amt")).toEqual({
      expansion: "Use a word that differs from the abbreviation.",
    });
    expect(abbreviationErrors("amt", "Änderung")).toEqual({});
  });
});

describe("Abbreviations, other paths", () => {
  const openAdd = async () => {
    await table();
    await userEvent.click(
      screen.getByRole("button", { name: "Add abbreviation" }),
    );
    return screen.findByRole("dialog", { name: "Add abbreviation" });
  };

  async function fill(dialog: HTMLElement, abbr: string, expansion: string) {
    await userEvent.type(within(dialog).getByLabelText("Abbreviation"), abbr);
    await userEvent.type(
      within(dialog).getByLabelText("Stands for"),
      expansion,
    );
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Add abbreviation" }),
    );
  }

  it("searches at once on Enter and drops an emptied search", async () => {
    const { router } = renderAbbreviations();
    await table();
    const box = screen.getByRole("searchbox", { name: "Search abbreviations" });
    await userEvent.type(box, "rm{Enter}");
    await waitFor(() => {
      expect(router.state.location.search).toMatchObject({ q: "rm" });
    });
    await userEvent.clear(box);
    await userEvent.keyboard("{Enter}");
    await waitFor(() => {
      expect(router.state.location.search).not.toHaveProperty("q");
    });
  });

  it("offers no Clear search when the list is simply empty", async () => {
    renderAbbreviations({ rows: [] });
    expect(await screen.findByText("No abbreviations match")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Clear search" })).toBeNull();
  });

  it("retries a failed folder list", async () => {
    let asked = 0;
    renderApp("/glossary/abbreviations", {
      permissions: READER,
      handlers: [
        http.get("*/api/v1/identity/folders", () => {
          asked += 1;
          return asked === 1
            ? HttpResponse.json(
                { type: "about:blank", title: "Unavailable", status: 503 },
                {
                  status: 503,
                  headers: { "content-type": "application/problem+json" },
                },
              )
            : HttpResponse.json({
                items: [rootFolder, acme],
                next_cursor: null,
              });
        }),
        http.get("*/api/v1/glossary/abbreviations", () =>
          HttpResponse.json({
            items: [builtin("amt", "amount")],
            next_cursor: null,
          }),
        ),
      ],
    });
    await userEvent.click(
      await screen.findByRole("button", { name: "Retry loading" }),
    );
    expect(await table()).toBeVisible();
  });

  it("sends the caret to the word when only the word is wrong", async () => {
    const { calls } = renderAbbreviations();
    const dialog = await openAdd();
    await fill(dialog, "amt", "two words");
    expect(within(dialog).getByLabelText("Stands for")).toHaveFocus();
    expect(calls.added).toHaveLength(0);
  });

  it("puts a refused short form on its field, and shows a failed request in an alert", async () => {
    let answer = 0;
    renderAbbreviations({
      add: () => {
        answer += 1;
        return answer === 1
          ? HttpResponse.json(
              {
                type: "urn:dc:problem:validation-error",
                title: "Unprocessable Content",
                status: 422,
                errors: [{ pointer: "/body/abbr", detail: "Value error" }],
              },
              {
                status: 422,
                headers: { "content-type": "application/problem+json" },
              },
            )
          : HttpResponse.error();
      },
    });
    const dialog = await openAdd();
    await fill(dialog, "stl", "settlement");
    expect(
      await within(dialog).findByText(
        "Use 1 to 12 lowercase letters or digits, for example amt.",
      ),
    ).toBeVisible();
    expect(within(dialog).queryByText("Value error")).toBeNull();
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Add abbreviation" }),
    );
    expect(
      await within(dialog).findByText("Check your connection and try again."),
    ).toBeVisible();
  });

  it("cannot be closed while the add runs", async () => {
    let release: () => void = () => undefined;
    const wait = new Promise<void>((resolve) => {
      release = resolve;
    });
    renderAbbreviations({
      add: () =>
        wait.then(() =>
          HttpResponse.json(own("stl", "settlement"), { status: 201 }),
        ) as unknown as Response,
    });
    const dialog = await openAdd();
    await fill(dialog, "stl", "settlement");
    await userEvent.keyboard("{Escape}");
    expect(screen.getByRole("dialog")).toBeVisible();
    release();
    expect(await screen.findByText("Abbreviation added")).toBeVisible();
  });

  it("opens empty again after being closed without adding", async () => {
    const { calls } = renderAbbreviations();
    let dialog = await openAdd();
    await userEvent.type(within(dialog).getByLabelText("Abbreviation"), "stl");
    await userEvent.keyboard("{Escape}");
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    dialog = await openAdd();
    expect(within(dialog).getByLabelText("Abbreviation")).toHaveValue("");
    const close = within(dialog)
      .getAllByRole("button")
      .find(
        (button) =>
          button.textContent === glossaryCopy.abbreviations.keepClosed,
      );
    if (close === undefined) throw new Error("no close button");
    await userEvent.click(close);
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    expect(calls.added).toHaveLength(0);
  });
});

describe("abbreviations when the caller's access cannot be read", () => {
  it("shows that failure with a retry", async () => {
    renderApp("/glossary/abbreviations", {
      folders: [rootFolder, acme],
      me: makeMe(),
      handlers: [
        http.get("*/api/v1/glossary/abbreviations", () =>
          HttpResponse.json({ items: [], next_cursor: null }),
        ),
        http.get("*/api/v1/identity/me/capabilities", () =>
          HttpResponse.json(
            { type: "urn:dc:problem:broken", title: "No access", status: 500 },
            {
              status: 500,
              headers: { "Content-Type": "application/problem+json" },
            },
          ),
        ),
      ],
    });
    expect(
      await screen.findByText("No access", {}, { timeout: 20000 }),
    ).toBeVisible();
  });
});
