// "Confirm still valid" edges (Review overdue): the dialog cannot be closed while the confirm
// runs, a term answered without a review date names the default one, and a reopened dialog drops
// the old refusal. Also how a group owner reads, in the list and on the term page.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { tokenStore } from "@/auth/tokenStore";
import {
  overdueFixture,
  termFixture,
  termVersionFixture,
} from "@/test/glossary-fixtures";
import { http, HttpResponse } from "@/test/msw";
import { makeFolder, renderApp, rootFolder } from "@/test/renderApp";
import { inTwelveMonths } from "./ApproveDialog";
import { formatDay, todayIso } from "./copy";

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
const GROUP = {
  type: "group",
  id: "0193a5b2-0000-7000-8000-0000000000cc",
} as const;

function renderOverdue(confirm: () => Response | Promise<Response>) {
  return renderApp("/glossary/overdue", {
    folders: [rootFolder, acme],
    permissions: ["folder:read", "glossary:read-approved", "glossary:read"],
    handlers: [
      http.get("*/api/v1/glossary/overdue", () =>
        HttpResponse.json({
          items: [overdueFixture({ owner: GROUP })],
          next_cursor: null,
        }),
      ),
      http.post("*/api/v1/glossary/terms/:id/confirm", confirm),
    ],
  });
}

async function open() {
  await userEvent.click(
    await screen.findByRole("button", { name: "Confirm still valid" }),
  );
  return screen.findByRole("dialog");
}

const run = (dialog: HTMLElement) =>
  userEvent.click(
    within(dialog).getByRole("button", { name: "Confirm still valid" }),
  );

async function closed() {
  await waitFor(() => {
    expect(screen.queryByRole("dialog")).toBeNull();
  });
}

describe("Confirm still valid", () => {
  it("cannot be closed while it runs", async () => {
    let release: () => void = () => undefined;
    const wait = new Promise<void>((resolve) => {
      release = resolve;
    });
    renderOverdue(async () => {
      await wait;
      return HttpResponse.json(termFixture({ review_by: null }));
    });
    const dialog = await open();
    await run(dialog);
    await userEvent.keyboard("{Escape}");
    expect(screen.getByRole("dialog")).toBeVisible();
    release();
    expect(
      await screen.findByText(
        `Review date for Customer ID moved to ${formatDay(inTwelveMonths(todayIso()))}`,
      ),
    ).toBeVisible();
    await closed();
  });

  it("drops the old refusal when opened again", async () => {
    renderOverdue(() =>
      HttpResponse.json(
        {
          type: "about:blank",
          title: "Conflict",
          status: 409,
          detail: "Already confirmed.",
        },
        {
          status: 409,
          headers: { "content-type": "application/problem+json" },
        },
      ),
    );
    let dialog = await open();
    await run(dialog);
    expect(await within(dialog).findByText("Already confirmed.")).toBeVisible();
    await userEvent.keyboard("{Escape}");
    await closed();
    dialog = await open();
    expect(within(dialog).queryByText("Already confirmed.")).toBeNull();
  });
});

describe("a group owner", () => {
  it("reads as its kind and short id, with the full id as the tooltip", async () => {
    renderOverdue(() => HttpResponse.json(termFixture()));
    const cell = await screen.findByTitle(GROUP.id);
    expect(cell).toHaveTextContent(/Group 0193a5b2$/);
  });

  it("reads the same way in the term page's header facts", async () => {
    renderApp("/glossary/terms/term-1", {
      folders: [rootFolder, acme],
      permissions: ["folder:read", "glossary:read-approved", "glossary:read"],
      handlers: [
        http.get("*/api/v1/glossary/terms/:id", () =>
          HttpResponse.json(
            termFixture({
              current_version: termVersionFixture({ owner: GROUP }),
            }),
          ),
        ),
      ],
    });
    await screen.findByRole("heading", { level: 1, name: /Customer ID/ });
    expect(
      await screen.findByText(/Owner.*Group 0193a5b2/, { exact: false }),
    ).toBeVisible();
  });
});

describe("Confirm still valid on the term page", () => {
  it("starts clean when the same dialog is opened a second time", async () => {
    renderApp("/glossary/terms/term-1", {
      folders: [rootFolder, acme],
      permissions: [
        "folder:read",
        "glossary:read-approved",
        "glossary:read",
        "glossary:approve",
      ],
      handlers: [
        http.get("*/api/v1/glossary/terms/:id", () =>
          HttpResponse.json(termFixture({ review_by: "2020-01-01" })),
        ),
        http.post("*/api/v1/glossary/terms/:id/confirm", () =>
          HttpResponse.json(
            {
              type: "about:blank",
              title: "Conflict",
              status: 409,
              detail: "Already confirmed.",
            },
            {
              status: 409,
              headers: { "content-type": "application/problem+json" },
            },
          ),
        ),
      ],
    });
    await screen.findByRole("heading", { level: 1, name: /Customer ID/ });
    const openIt = async () => {
      await userEvent.click(
        (
          await screen.findAllByRole("button", { name: "Confirm still valid" })
        )[0] as HTMLElement,
      );
      return screen.findByRole("dialog");
    };
    let dialog = await openIt();
    await run(dialog);
    expect(await within(dialog).findByText("Already confirmed.")).toBeVisible();
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Keep current date" }),
    );
    await closed();
    dialog = await openIt();
    expect(within(dialog).queryByText("Already confirmed.")).toBeNull();
  });
});
