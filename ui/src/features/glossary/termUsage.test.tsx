// The term page Where used tab: contracts linked to their version page with the bound columns
// and SemVer, "Load more contracts" by cursor, the empty state, and never a total.
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { HttpResponseResolver } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";
import { tokenStore } from "@/auth/tokenStore";
import { termFixture, termUsageItemFixture } from "@/test/glossary-fixtures";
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

function renderUsage(usage: HttpResponseResolver) {
  return renderApp("/glossary/terms/term-1/usage", {
    folders: [rootFolder, acme],
    permissions: ["folder:read", "glossary:read-approved"],
    handlers: [
      http.get("*/api/v1/glossary/terms/:id/usage", usage),
      http.get("*/api/v1/glossary/terms/:id", () =>
        HttpResponse.json(termFixture()),
      ),
    ],
  });
}

describe("Where used", () => {
  it("lists the contracts, links the version and loads more by cursor", async () => {
    const user = userEvent.setup();
    renderUsage(({ request }) => {
      const cursor = new URL(request.url).searchParams.get("cursor");
      return HttpResponse.json(
        cursor === null
          ? {
              items: [
                termUsageItemFixture({
                  older: [
                    { version_id: "version-0", semver: "1.1.0", majors: [1] },
                  ],
                  more_versions: true,
                }),
              ],
              next_cursor: "next",
            }
          : {
              items: [
                termUsageItemFixture({
                  contract_id: "contract-2",
                  name: "Invoices",
                }),
              ],
              next_cursor: null,
            },
      );
    });
    const table = await screen.findByRole("table", {
      name: "Contracts that bind this term",
    });
    const link = within(table).getByRole("link", { name: "Orders" });
    expect(link).toHaveAttribute(
      "href",
      "/contracts/contract-1/versions/1.2.0",
    );
    expect(within(table).getByText("customer_id (v1)")).toBeInTheDocument();
    expect(
      within(table).getByRole("link", { name: "1.1.0" }),
    ).toBeInTheDocument();
    expect(within(table).getByText("and more versions")).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Where used" }),
    ).toBeInTheDocument();
    await user.click(
      screen.getByRole("button", { name: "Load more contracts" }),
    );
    expect(
      await within(table).findByRole("link", { name: "Invoices" }),
    ).toBeInTheDocument();
    expect(screen.queryByText(/\d+ contracts/)).toBeNull();
  });

  it("says when no visible contract uses the term", async () => {
    renderUsage(() => HttpResponse.json({ items: [], next_cursor: null }));
    expect(
      await screen.findByText("No contract you can see uses this term"),
    ).toBeInTheDocument();
  });
});
