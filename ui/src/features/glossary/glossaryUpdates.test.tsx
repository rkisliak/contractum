// Home's "Glossary updates" card for contract editors: the contracts whose bound terms moved on,
// Load more by cursor, no count, no card when nothing moved on, and no request without
// contract:update anywhere.
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { HttpResponseResolver } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";
import { tokenStore } from "@/auth/tokenStore";
import { glossaryUpdateFixture } from "@/test/glossary-fixtures";
import { http, HttpResponse } from "@/test/msw";
import { makeFolder, renderApp, rootFolder } from "@/test/renderApp";
import { updateLine } from "./GlossaryUpdatesNotice";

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
const EDITOR = ["folder:read", "contract:read", "contract:update"];

function item(n: number) {
  return {
    contract_id: `c-${String(n)}`,
    folder_id: "acme-id",
    name: `Contract ${String(n)}`,
    odcs_id: `contract-${String(n)}`,
    semver: "1.0.0",
    version_id: `v-${String(n)}`,
    updates: [glossaryUpdateFixture()],
  };
}

function renderHome(permissions: string[], list?: HttpResponseResolver) {
  return renderApp("/", {
    folders: [rootFolder, acme],
    permissions,
    handlers: list
      ? [http.get("*/api/v1/contracts/glossary-updates", list)]
      : [],
  });
}

async function settled() {
  await screen.findByLabelText("Account summary");
  await new Promise((resolve) => setTimeout(resolve, 50));
}

describe("Home glossary updates", () => {
  it("lists the contracts with moved-on terms and loads more", async () => {
    const user = userEvent.setup();
    renderHome(EDITOR, ({ request }) => {
      const cursor = new URL(request.url).searchParams.get("cursor");
      return HttpResponse.json(
        cursor === null
          ? { items: [item(1)], next_cursor: "next" }
          : { items: [item(2)], next_cursor: null },
      );
    });
    const heading = await screen.findByRole("heading", {
      name: "Glossary updates",
    });
    const card = within(heading.closest("section") ?? document.body);
    expect(card.getByRole("link", { name: "Contract 1" })).toHaveAttribute(
      "href",
      "/contracts/c-1",
    );
    expect(
      card.getByRole("link", { name: "Customer ID: bound to v1, now v2" }),
    ).toBeInTheDocument();
    await user.click(card.getByRole("button", { name: "Load more" }));
    expect(
      await card.findByRole("link", { name: "Contract 2" }),
    ).toBeInTheDocument();
    expect(card.queryByRole("button", { name: "Load more" })).toBeNull();
  });

  it("shows no card when nothing moved on", async () => {
    renderHome(EDITOR, () =>
      HttpResponse.json({ items: [], next_cursor: null }),
    );
    await settled();
    expect(
      screen.queryByRole("heading", { name: "Glossary updates" }),
    ).toBeNull();
  });

  it("asks nothing without contract:update", async () => {
    renderHome(["folder:read", "contract:read"]);
    await settled();
    expect(
      screen.queryByRole("heading", { name: "Glossary updates" }),
    ).toBeNull();
  });
});

describe("updateLine", () => {
  it("names a newer major or a deprecation", () => {
    expect(updateLine(glossaryUpdateFixture())).toBe(
      "Customer ID: bound to v1, now v2",
    );
    expect(
      updateLine(
        glossaryUpdateFixture({ state: "deprecated", current_major: null }),
      ),
    ).toBe("Customer ID: bound to v1, deprecated");
  });
});
