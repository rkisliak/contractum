// Dismissing the copy-by-hand notice, comparing two other versions, and cancelling an edit of a
// candidate's meaning.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { tokenStore } from "@/auth/tokenStore";
import {
  termFixture,
  termHistoryFixture,
  termUsageItemFixture,
  termVersionListItemFixture,
} from "@/test/glossary-fixtures";
import { glossaryCopy } from "./copy";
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

function render(path: string) {
  return renderApp(path, {
    folders: [rootFolder, acme],
    permissions: ["folder:read", "glossary:read-approved", "glossary:read"],
    handlers: [
      http.get("*/api/v1/glossary/terms/:id/versions", () =>
        HttpResponse.json({
          items: [3, 2, 1].map((n) =>
            termVersionListItemFixture({
              id: `v-${String(n)}`,
              version: `${String(n)}.0`,
              major: n,
            }),
          ),
          next_cursor: null,
        }),
      ),
      http.get("*/api/v1/glossary/terms/:id", () =>
        HttpResponse.json(termFixture()),
      ),
    ],
  });
}

describe("term page", () => {
  it("lets the copy-by-hand notice be dismissed", async () => {
    const user = userEvent.setup();
    render("/glossary/terms/term-1");
    await user.click(
      await screen.findByRole("button", { name: "More actions" }),
    );
    vi.spyOn(navigator.clipboard, "writeText").mockRejectedValueOnce(
      new Error("denied"),
    );
    await user.click(
      await screen.findByRole("menuitem", { name: "Copy term link" }),
    );
    await user.click(
      await screen.findByRole("button", { name: "Dismiss alert" }),
    );
    expect(screen.queryByText(/clipboard is unavailable/)).toBeNull();
  });

  it("compares the two versions the reader picks", async () => {
    const user = userEvent.setup();
    const { router } = render("/glossary/terms/term-1/versions");
    const form = await screen.findByRole("form", { name: /Compare/ });
    const from = within(form).getByRole("combobox", { name: /From/ });
    const to = within(form).getByRole("combobox", { name: /To/ });
    await user.selectOptions(from, "v-1");
    await user.selectOptions(to, "v-2");
    await user.click(within(form).getByRole("button", { name: /Compare/ }));
    await waitFor(() => {
      expect(router.state.location.search).toEqual({
        from: "v-1",
        to: "v-2",
      });
    });
  });
});

describe("term versions and history edges", () => {
  function renderTab(path: string, items: unknown[], next: string | null) {
    renderApp(`/glossary/terms/term-1/${path}`, {
      folders: [rootFolder, acme],
      permissions: ["folder:read", "glossary:read-approved", "glossary:read"],
      handlers: [
        http.get("*/api/v1/glossary/terms/:id/versions", () =>
          HttpResponse.json({ items, next_cursor: next }),
        ),
        http.get("*/api/v1/glossary/terms/:id/history", () =>
          HttpResponse.json({ items, next_cursor: next }),
        ),
        http.get("*/api/v1/glossary/terms/:id", () =>
          HttpResponse.json(termFixture()),
        ),
      ],
    });
  }

  const two = [
    termVersionListItemFixture({ id: "v-2", version: "2.0" }),
    termVersionListItemFixture({ id: "v-1" }),
  ];

  it("shows the versions a shared link names", async () => {
    renderTab("versions?from=v-1&to=v-2", two, null);
    const form = await screen.findByRole("form", { name: /Compare/ });
    const [from, to] = within(form).getAllByRole("combobox");
    expect(from).toHaveValue("v-1");
    expect(to).toHaveValue("v-2");
  });

  it("says a version named by the link is not loaded yet", async () => {
    renderTab("versions?from=old&to=v-2", two, "c2");
    expect(await screen.findByRole("status")).toHaveTextContent(/load/i);
  });

  it("compares nothing when one named version does not exist", async () => {
    renderTab("versions?from=v-1&to=gone", two, null);
    await screen.findByRole("form", { name: /Compare/ });
    expect(screen.queryByText(/Changes from/)).toBeNull();
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("shows no comparison or hint for a single version", async () => {
    renderTab("versions?from=old&to=gone", [two[0]], "c2");
    await screen.findByRole("table");
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("shows a history row with a version and no change type", async () => {
    renderTab(
      "history",
      [termHistoryFixture({ version: "1.0", change_type: null })],
      null,
    );
    expect(
      await screen.findByText("Version 1.0", { selector: "td *" }),
    ).toBeInTheDocument();
    expect(screen.queryByText("New term")).toBeNull();
  });
});

describe("Where used with older versions only", () => {
  it("does not claim there are more", async () => {
    renderApp("/glossary/terms/term-1/usage", {
      folders: [rootFolder, acme],
      permissions: ["folder:read", "glossary:read-approved"],
      handlers: [
        http.get("*/api/v1/glossary/terms/:id/usage", () =>
          HttpResponse.json({
            items: [
              termUsageItemFixture({
                older: [{ version_id: "o", semver: "1.1.0", majors: [1] }],
                more_versions: false,
              }),
              termUsageItemFixture({
                contract_id: "contract-2",
                older: [],
                more_versions: true,
              }),
            ],
            next_cursor: null,
          }),
        ),
        http.get("*/api/v1/glossary/terms/:id", () =>
          HttpResponse.json(termFixture()),
        ),
      ],
    });
    expect(
      await screen.findByRole("link", { name: "1.1.0" }),
    ).toBeInTheDocument();
    expect(screen.getAllByText("and more versions")).toHaveLength(1);
  });
});

describe("comparing a version that is not loaded yet", () => {
  it("says it is not loaded while more versions remain", async () => {
    renderApp("/glossary/terms/term-1/versions?from=v-old&to=v-2", {
      folders: [rootFolder, acme],
      permissions: ["folder:read", "glossary:read-approved", "glossary:read"],
      handlers: [
        http.get("*/api/v1/glossary/terms/:id/versions", () =>
          HttpResponse.json({
            items: [3, 2].map((n) =>
              termVersionListItemFixture({
                id: `v-${String(n)}`,
                version: `${String(n)}.0`,
                major: n,
              }),
            ),
            next_cursor: "older",
          }),
        ),
        http.get("*/api/v1/glossary/terms/:id", () =>
          HttpResponse.json(termFixture()),
        ),
      ],
    });
    expect(
      await screen.findByText(glossaryCopy.versions.notLoaded),
    ).toBeVisible();
  });
});
