// The smaller paths of the term list and the term page menu: Import terms from the empty list and
// from the phone menu, the PII and owner filters, and dismissing each confirmation unchanged.
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { tokenStore } from "@/auth/tokenStore";
import { termFixture } from "@/test/glossary-fixtures";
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
const folders = [rootFolder, acme];
const STEWARD = [
  "folder:read",
  "glossary:read-approved",
  "glossary:read",
  "glossary:propose",
  "glossary:approve",
  "glossary:deprecate",
  "glossary:curate",
];
const ME = "local:11111111-1111-4111-8111-111111111111";

type User = ReturnType<typeof userEvent.setup>;

async function closeDialog(
  user: User,
  button?: string,
  role: "dialog" | "alertdialog" = "dialog",
) {
  const dialog = await screen.findByRole(role);
  if (button)
    await user.click(within(dialog).getByRole("button", { name: button }));
  else await user.keyboard("{Escape}");
  await waitFor(() => {
    expect(screen.queryByRole(role)).toBeNull();
  });
}

describe("term list", () => {
  function renderList() {
    const queries: URLSearchParams[] = [];
    const view = renderApp("/glossary/terms", {
      folders,
      permissions: STEWARD,
      handlers: [
        http.get("*/api/v1/glossary/terms", ({ request }) => {
          queries.push(new URL(request.url).searchParams);
          return HttpResponse.json({
            items: [],
            next_cursor: null,
            letters: [],
          });
        }),
      ],
    });
    return { ...view, queries };
  }

  it("opens Import terms from the empty list and from the phone menu", async () => {
    const user = userEvent.setup();
    renderList();
    await screen.findByRole("link", { name: "Propose term" });
    await waitFor(() => {
      expect(
        screen.getAllByRole("button", { name: "Import terms" }),
      ).toHaveLength(2);
    });
    for (const button of screen.getAllByRole("button", {
      name: "Import terms",
    })) {
      await user.click(button);
      expect(await screen.findByRole("dialog")).toHaveAccessibleName(
        /Import terms/,
      );
      await closeDialog(user);
    }
    await user.click(
      screen.getByRole("button", { name: "More actions", hidden: true }),
    );
    await user.click(
      await screen.findByRole("menuitem", { name: "Import terms" }),
    );
    expect(await screen.findByRole("dialog")).toHaveAccessibleName(
      /Import terms/,
    );
  });

  it("sends the PII filter and drops it again", async () => {
    const user = userEvent.setup();
    const { router, queries } = renderList();
    const pii = await screen.findByRole("combobox", {
      name: /Personal data|PII/,
    });
    await user.selectOptions(pii, "yes");
    await waitFor(() => {
      expect(router.state.location.search).toEqual({ pii: "yes" });
    });
    await waitFor(() => {
      expect(queries.at(-1)?.get("pii")).toBeTruthy();
    });
    await user.selectOptions(pii, "");
    await waitFor(() => {
      expect(router.state.location.search).toEqual({});
    });
  });

  it("applies the typed search when the search form is submitted", async () => {
    const { router } = renderList();
    const form = await screen.findByRole("search", {
      name: "Search and filter terms",
    });
    fireEvent.change(within(form).getByRole("searchbox"), {
      target: { value: "order" },
    });
    fireEvent.submit(form);
    await waitFor(() => {
      expect(router.state.location.search).toEqual({ q: "order" });
    });
  });

  it("shows a bookmarked state a reader may not choose, and clears filters one by one", async () => {
    const user = userEvent.setup();
    const { router } = renderApp(
      "/glossary/terms?state=proposed&classification=internal&q=x&folder=11111111-1111-4111-8111-111111111111",
      {
        folders,
        permissions: ["folder:read", "glossary:read-approved"],
        handlers: [
          http.get("*/api/v1/glossary/terms", () =>
            HttpResponse.json({ items: [], next_cursor: null, letters: [] }),
          ),
        ],
      },
    );
    const form = await screen.findByRole("search", {
      name: "Search and filter terms",
    });
    expect(within(form).getByRole("combobox", { name: "State" })).toHaveValue(
      "proposed",
    );
    await user.selectOptions(
      within(form).getByRole("combobox", { name: "Classification" }),
      "",
    );
    await user.selectOptions(
      within(form).getByRole("combobox", { name: /Scope/ }),
      "",
    );
    const box = within(form).getByRole("searchbox");
    await user.clear(box);
    await user.type(box, "{Enter}");
    await waitFor(() => {
      expect(router.state.location.search).toEqual({ state: "proposed" });
    });
  });

  it("offers a curator who cannot propose only the import on an empty list", async () => {
    renderApp("/glossary/terms", {
      folders,
      permissions: ["folder:read", "glossary:read-approved", "glossary:curate"],
      handlers: [
        http.get("*/api/v1/glossary/terms", () =>
          HttpResponse.json({ items: [], next_cursor: null, letters: [] }),
        ),
      ],
    });
    await waitFor(() => {
      expect(
        screen.getAllByRole("button", { name: "Import terms" }),
      ).toHaveLength(2);
    });
    expect(screen.queryByRole("link", { name: "Propose term" })).toBeNull();
  });

  it("clears a bookmarked owner filter", async () => {
    const user = userEvent.setup();
    const { router } = renderApp("/glossary/terms?owner=user%3Alocal%3Aada", {
      folders,
      permissions: STEWARD,
      handlers: [
        http.get("*/api/v1/glossary/terms", () =>
          HttpResponse.json({ items: [], next_cursor: null, letters: [] }),
        ),
      ],
    });
    const owner = await screen.findByRole("combobox", { name: "Owner" });
    await user.clear(owner);
    await waitFor(() => {
      expect(router.state.location.search).not.toHaveProperty("owner");
    });
  });
});

describe("term page confirmations", () => {
  function renderTerm() {
    const writes: string[] = [];
    renderApp("/glossary/terms/term-1", {
      folders,
      permissions: STEWARD,
      handlers: [
        http.get("*/api/v1/glossary/terms/:id", () =>
          HttpResponse.json(
            termFixture({
              pending_proposal: {
                version_id: "v-2",
                version: "1.1",
                proposed_by: ME,
                proposed_at: "2026-12-01T09:00:00Z",
              },
            }),
          ),
        ),
        http.post("*/api/v1/glossary/*", ({ request }) => {
          writes.push(new URL(request.url).pathname);
          return HttpResponse.json(termFixture());
        }),
      ],
    });
    return writes;
  }

  async function choose(user: User, item: string) {
    await user.click(
      await screen.findByRole("button", { name: "More actions" }),
    );
    await user.click(await screen.findByRole("menuitem", { name: item }));
  }

  it("writes nothing when each confirmation is dismissed", async () => {
    const user = userEvent.setup();
    const writes = renderTerm();
    await choose(user, "Confirm still valid");
    await closeDialog(user);
    await choose(user, "Withdraw proposal");
    await closeDialog(user, "Keep proposal", "alertdialog");
    await choose(user, "Deprecate term");
    await closeDialog(user, "Keep term", "alertdialog");
    expect(writes.filter((path) => !path.includes("check"))).toEqual([]);
  });
});
