// The folder Glossary tab through the real router: what applies (level, warn date, source folder)
// for every reader, the level choice only with glossary:mandate, a weaker level disabled with the
// reason, a save, a clear, and a 409 glossary-policy-weaker in the ProblemAlert.
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { RequestHandler } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";
import { tokenStore } from "@/auth/tokenStore";
import {
  glossaryPolicyFixture,
  policyLevelFixture,
} from "@/test/glossary-fixtures";
import { http, HttpResponse } from "@/test/msw";
import { makeFolder, renderApp, rootFolder } from "@/test/renderApp";
import { inheritedFloor } from "./GlossaryPolicyPanel";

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
  slug: "ledger",
  display_name: "Ledger",
  path: "acme/ledger",
  parent_id: "acme-id",
  kind: "team",
});
const READER = ["folder:read", "glossary:read-approved"];
const MANDATE = [...READER, "glossary:mandate"];

const inherited = glossaryPolicyFixture({
  effective: {
    mode: "matching",
    matching: policyLevelFixture({
      active: true,
      enforce_at: "2026-12-15T00:00:00Z",
      source_folder_id: "acme-id",
      grace_days: 30,
    }),
    every: policyLevelFixture(),
  },
});

function renderTab(
  permissions: string[],
  policy = inherited,
  extra: RequestHandler[] = [],
) {
  return renderApp("/folders/ledger-id/glossary", {
    folders: [rootFolder, acme, ledger],
    permissions,
    handlers: [
      ...extra,
      http.get("*/api/v1/validation/folders/:id/glossary-policy", () =>
        HttpResponse.json(policy),
      ),
    ],
  });
}

describe("folder Glossary tab", () => {
  it("shows a reader what applies here and no controls", async () => {
    renderTab(READER);
    const card = await screen.findByRole("heading", {
      name: "Mandatory glossary binding",
    });
    expect(card).toBeInTheDocument();
    expect(screen.getByText("Matching columns")).toBeInTheDocument();
    expect(screen.getByText(/^Warns until /)).toBeInTheDocument();
    expect(await screen.findByText("Set at Acme")).toBeInTheDocument();
    expect(
      screen.getByText("Nothing; this folder only inherits"),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Save level" }),
    ).not.toBeInTheDocument();
  });

  it("disables a level weaker than the inherited one and saves a stricter one", async () => {
    const user = userEvent.setup();
    let sent: unknown = null;
    renderTab(MANDATE, inherited, [
      http.put(
        "*/api/v1/validation/folders/:id/glossary-policy",
        async ({ request }) => {
          sent = await request.json();
          return HttpResponse.json(inherited);
        },
      ),
    ]);
    const group = await screen.findByRole("group", {
      name: "Level for this folder",
    });
    expect(within(group).getByRole("radio", { name: /^Off/ })).toBeDisabled();
    expect(
      await screen.findByText(
        "Set at Acme; lower folders can only be stricter",
      ),
    ).toBeInTheDocument();
    await user.click(
      within(group).getByRole("radio", { name: /^Every column/ }),
    );
    await user.click(screen.getByRole("button", { name: "Save level" }));
    expect(
      await screen.findByText("Glossary binding level saved"),
    ).toBeInTheDocument();
    expect(sent).toEqual({ mode: "every" });
  });

  it("shows a refusal in a problem alert", async () => {
    const user = userEvent.setup();
    renderTab(MANDATE, glossaryPolicyFixture(), [
      http.put("*/api/v1/validation/folders/:id/glossary-policy", () =>
        HttpResponse.json(
          {
            type: "https://contractum.dev/problems/glossary-policy-weaker",
            title: "Weaker than a folder above",
            status: 409,
            detail: "A folder above already requires a stronger level.",
          },
          {
            status: 409,
            headers: { "content-type": "application/problem+json" },
          },
        ),
      ),
    ]);
    expect(
      await screen.findByText("Off: matching columns get a suggestion only"),
    ).toBeInTheDocument();
    await user.click(
      await screen.findByRole("radio", { name: /^Matching columns/ }),
    );
    await user.click(screen.getByRole("button", { name: "Save level" }));
    expect(
      await screen.findByText("Weaker than a folder above"),
    ).toBeInTheDocument();
  });

  it("clears the folder's own level with Off", async () => {
    const user = userEvent.setup();
    let cleared = false;
    const own = glossaryPolicyFixture({
      own: {
        folder_id: "ledger-id",
        mode: "matching",
        grace_days: 30,
        matching_enforce_at: "2026-12-15T00:00:00Z",
        every_enforce_at: null,
      } as never,
      effective: {
        mode: "matching",
        matching: policyLevelFixture({
          active: true,
          enforced: true,
          source_folder_id: "ledger-id",
        }),
        every: policyLevelFixture(),
      },
    });
    renderTab(MANDATE, own, [
      http.delete("*/api/v1/validation/folders/:id/glossary-policy", () => {
        cleared = true;
        return new HttpResponse(null, { status: 204 });
      }),
    ]);
    expect(await screen.findByText("Enforced")).toBeInTheDocument();
    expect(screen.getByText("Set at this folder")).toBeInTheDocument();
    await user.click(screen.getByRole("radio", { name: /^Off/ }));
    await user.click(screen.getByRole("button", { name: "Save level" }));
    expect(
      await screen.findByText("Glossary binding level saved"),
    ).toBeInTheDocument();
    expect(cleared).toBe(true);
  });

  it("renders NotAvailable without the read capability", async () => {
    renderTab(["folder:read"]);
    expect(
      await screen.findByText(/glossary binding switch of this folder/),
    ).toBeInTheDocument();
  });
});

describe("folder Glossary tab states", () => {
  const every = (source: string | null) =>
    glossaryPolicyFixture({
      effective: {
        mode: "every",
        matching: policyLevelFixture(),
        every: policyLevelFixture({
          active: true,
          enforce_at: null,
          source_folder_id: source,
        }),
      },
    });

  it("only allows the strictest level under an inherited every-column rule", async () => {
    // The source folder is not readable, so it is named only as a folder above.
    renderTab(MANDATE, every("hidden-id"), [
      http.get(
        "*/api/v1/identity/folders/hidden-id",
        () => new HttpResponse(null, { status: 404 }),
      ),
    ]);
    const group = await screen.findByRole("group", {
      name: "Level for this folder",
    });
    expect(
      within(group).getByRole("radio", { name: /^Matching columns/ }),
    ).toBeDisabled();
    expect(
      within(group).getByRole("radio", { name: /^Every column/ }),
    ).toBeEnabled();
    expect(screen.getByText("Enforced")).toBeInTheDocument();
    expect(
      screen.getByText(/lower folders can only be stricter/),
    ).toBeInTheDocument();
  });

  it("names no source for a level without one", async () => {
    renderTab(READER, every(null));
    expect(await screen.findByText("Every column")).toBeInTheDocument();
    expect(screen.queryByText(/^Set at /)).not.toBeInTheDocument();
  });

  it("shows a failed read with a retry that loads the policy", async () => {
    const user = userEvent.setup();
    let fail = true;
    renderTab(READER, inherited, [
      http.get("*/api/v1/validation/folders/:id/glossary-policy", () =>
        fail
          ? HttpResponse.json(
              { title: "Validation is unavailable", status: 403 },
              {
                status: 403,
                headers: { "content-type": "application/problem+json" },
              },
            )
          : HttpResponse.json(inherited),
      ),
    ]);
    expect(
      await screen.findByText("Validation is unavailable"),
    ).toBeInTheDocument();
    fail = false;
    await user.click(screen.getByRole("button", { name: /try again|retry/i }));
    expect(await screen.findByText("Matching columns")).toBeInTheDocument();
  });
});

describe("inheritedFloor", () => {
  it("names the strongest level set above, never the folder's own", () => {
    expect(inheritedFloor(inherited)).toEqual({
      mode: "matching",
      sourceId: "acme-id",
    });
    expect(inheritedFloor(glossaryPolicyFixture())).toBeNull();
  });
});
