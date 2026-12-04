// The A-Z strip of /glossary/terms through the real router: a filter nav, never anchors. Letters
// without a visible term are disabled spans from the server's `letters`; a letter keeps the other
// filters, "All" clears it, search and letter combine, and without `letters` every letter links.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { GlossaryTermListItem } from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import { http, HttpResponse } from "@/test/msw";
import { makeFolder, renderApp, rootFolder } from "@/test/renderApp";

vi.setConfig({ testTimeout: 60000 });

afterEach(() => {
  tokenStore.clear();
});

const folders = [
  rootFolder,
  makeFolder({
    id: "acme-id",
    slug: "acme",
    display_name: "Acme",
    path: "acme",
  }),
];
const READER = ["folder:read", "glossary:read-approved"];

const term: GlossaryTermListItem = {
  id: "term-1",
  name: "Customer ID",
  meaning_preview: "The number that identifies one customer.",
  logical_type: "string",
  format: null,
  classification: "internal",
  pii: false,
  state: "approved",
  review_by: null,
  overdue: false,
  folder_id: "acme-id",
  organization_id: "acme-id",
  matched: null,
};

function strip() {
  return screen.getByRole("navigation", { name: "Filter by first letter" });
}

describe("A-Z strip", () => {
  it("links the letters with visible terms and disables the others", async () => {
    renderApp("/glossary/terms", {
      folders,
      permissions: READER,
      handlers: [
        http.get("*/api/v1/glossary/terms", () =>
          HttpResponse.json({
            items: [term],
            next_cursor: null,
            letters: ["C", "O", "#"],
          }),
        ),
      ],
    });
    await screen.findByRole("link", { name: "Customer ID" });
    const nav = strip();
    const items = within(nav).getAllByRole("listitem");
    expect(items.map((item) => item.textContent)).toEqual([
      "All",
      ...Array.from({ length: 26 }, (_, index) =>
        String.fromCharCode(65 + index),
      ),
      "#",
    ]);
    const all = within(nav).getByRole("link", { name: "All" });
    expect(all).toHaveAttribute("aria-current", "page");
    expect(within(nav).getByRole("link", { name: "C" })).toHaveAttribute(
      "href",
      "/glossary/terms?letter=C",
    );
    expect(within(nav).getByRole("link", { name: "#" })).toHaveAttribute(
      "href",
      "/glossary/terms?letter=%23",
    );
    // A letter without a visible term is a span: not a link, not focusable.
    expect(within(nav).queryByRole("link", { name: "A" })).toBeNull();
    const a = within(nav).getByText("A");
    expect(a.tagName).toBe("SPAN");
    expect(a).toHaveAttribute("aria-disabled", "true");
    expect(a).not.toHaveAttribute("tabindex");
    expect(within(nav).getAllByRole("link")).toHaveLength(4);
  });

  it("sets ?letter= keeping the other filters, combines with search, and All clears it", async () => {
    const user = userEvent.setup();
    const seen: Record<string, string>[] = [];
    const { router } = renderApp(
      "/glossary/terms?q=cust&classification=internal",
      {
        folders,
        permissions: READER,
        handlers: [
          http.get("*/api/v1/glossary/terms", ({ request }) => {
            seen.push(
              Object.fromEntries(new URL(request.url).searchParams.entries()),
            );
            return HttpResponse.json({
              items: [term],
              next_cursor: null,
              letters: ["C"],
            });
          }),
        ],
      },
    );
    await screen.findByRole("link", { name: "Customer ID" });
    await user.click(within(strip()).getByRole("link", { name: "C" }));
    await waitFor(() => {
      expect(router.state.location.search).toEqual({
        q: "cust",
        classification: "internal",
        letter: "C",
      });
    });
    await waitFor(() => {
      expect(seen.at(-1)).toEqual({
        limit: "50",
        q: "cust",
        classification: "internal",
        letter: "C",
      });
    });
    const current = within(strip()).getByRole("link", { name: "C" });
    expect(current).toHaveAttribute("aria-current", "page");
    expect(
      within(strip()).getByRole("link", { name: "All" }),
    ).not.toHaveAttribute("aria-current");
    await user.click(within(strip()).getByRole("link", { name: "All" }));
    await waitFor(() => {
      expect(router.state.location.search).toEqual({
        q: "cust",
        classification: "internal",
      });
    });
  });

  it("keeps the current letter a link even when no term starts with it any more", async () => {
    renderApp("/glossary/terms?letter=z", {
      folders,
      permissions: READER,
      handlers: [
        http.get("*/api/v1/glossary/terms", () =>
          HttpResponse.json({ items: [], next_cursor: null, letters: ["C"] }),
        ),
      ],
    });
    // A lower-case letter in a shared URL reads as its capital.
    expect(
      await screen.findByRole("heading", {
        name: "No terms match these filters.",
      }),
    ).toBeVisible();
    expect(within(strip()).getByRole("link", { name: "Z" })).toHaveAttribute(
      "aria-current",
      "page",
    );
  });

  it("links every letter while the set is loading or when the list fails", async () => {
    renderApp("/glossary/terms", {
      folders,
      permissions: READER,
      handlers: [
        http.get("*/api/v1/glossary/terms", () =>
          HttpResponse.json(
            {
              type: "urn:dc:problem:test",
              title: "Term list failed",
              status: 500,
            },
            {
              status: 500,
              headers: { "Content-Type": "application/problem+json" },
            },
          ),
        ),
      ],
    });
    expect(await screen.findByText("Term list failed")).toBeVisible();
    expect(within(strip()).getAllByRole("link")).toHaveLength(28);
  });
});
