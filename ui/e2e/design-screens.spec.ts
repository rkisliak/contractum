// Design screenshots (data-contracts-enterprise): home, /folders, a folder page and its contracts,
// /contracts, a contract and its versions, the rule set editor, the audit log and the Mail settings tab, written to test-results/design/<page>-<project>.png in both the
// light (chromium) and dark (chromium-dark) projects for a visual review. Read-only. A second test
// shoots contract authoring (the New contract form in YAML and JSON, the draft editor).
import { expect, pasteIntoEditor, test } from "./fixtures";
import { adminApi, signIn } from "./journey-helpers";

type Page_<T> = { items: T[] };
type Folder = { id: string; path: string; kind: string };

test("design screenshots of the main screens", async ({ page }, info) => {
  test.setTimeout(180_000);
  const api = await adminApi();
  let ledger: Folder | undefined;
  let orders: { id: string } | undefined;
  let ruleSet: { id: string } | undefined;
  try {
    const folders = await api.get<Page_<Folder>>("identity/folders?limit=100");
    ledger = folders.items.find((f) => f.path === "acme/payments/ledger");
    const acme = folders.items.find((f) => f.path === "acme");
    if (ledger) {
      const contracts = await api.get<Page_<{ id: string }>>(
        `contracts/contracts?folder_id=${ledger.id}&odcs_id=urn:acme:ledger:orders`,
      );
      orders = contracts.items[0];
    }
    if (acme) {
      const sets = await api.get<Page_<{ id: string; name: string }>>(
        `validation/folders/${acme.id}/rule-sets`,
      );
      ruleSet = sets.items.find((r) => r.name === "acme-baseline");
    }
  } finally {
    await api.dispose();
  }

  await page.setViewportSize({ width: 1440, height: 960 });
  await signIn(page);
  const shots: [string, string | null][] = [
    ["home", "/"],
    ["folders", "/folders"],
    ["folder", ledger ? `/folders/${ledger.id}` : null],
    ["folder-contracts", ledger ? `/folders/${ledger.id}/contracts` : null],
    ["contracts", "/contracts"],
    ["contract", orders ? `/contracts/${orders.id}` : null],
    ["contract-versions", orders ? `/contracts/${orders.id}/versions` : null],
    ["rule-set-editor", ruleSet ? `/rule-sets/${ruleSet.id}?tab=draft` : null],
    ["audit", "/audit"],
    ["settings-mail", "/admin/settings?tab=mail"],
  ];
  for (const [name, path] of shots) {
    if (path === null) continue;
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 }).first()).toBeVisible({
      timeout: 15_000,
    });
    await page.waitForLoadState("networkidle").catch(() => undefined);
    await expect(page.locator("[aria-busy='true']"))
      .toHaveCount(0, { timeout: 10_000 })
      .catch(() => undefined);
    if (name === "folders") {
      // The tree as the user guide shows it: contracts listed and every folder open.
      await page.getByLabel("Show contracts in tree").check();
      await page.getByRole("button", { name: "Expand all" }).click();
      await expect(
        page.getByRole("button", { name: "Expand all" }),
      ).toBeDisabled({
        timeout: 15_000,
      });
      // Expanding starts the contract fetches after the button settles: wait until contract rows
      // have arrived, then until no loading row is left.
      await expect(
        page.getByRole("row", { name: /orders/i }).first(),
      ).toBeVisible({
        timeout: 15_000,
      });
      await expect(page.locator("[aria-busy='true']")).toHaveCount(0, {
        timeout: 15_000,
      });
    }
    await page.screenshot({
      path: `test-results/design/${name}-${info.project.name}.png`,
      // One window, as a user sees it: on a longer page a full-page shot ends the fixed sidebar
      // halfway down.
      fullPage: false,
    });
  }
});

// Contract authoring: the "New contract" form with a realistic ODCS document pasted into the YAML
// editor (never submitted), the same form in JSON, and the draft editor after "Validate draft".
const SAMPLE_YAML = `apiVersion: v3.1.0
kind: DataContract
id: urn:acme:payments:ledger:settlements
name: Settlements
version: 0.1.0
status: draft
domain: payments
description:
  purpose: Daily card settlements per merchant, used by finance reconciliation.
team:
  name: ledger
schema:
  - name: settlements
    physicalType: table
    description: One row per settled card transaction.
    properties:
      - name: settlement_id
        logicalType: string
        required: true
        primaryKey: true
      - name: merchant_id
        logicalType: string
        required: true
      - name: amount
        logicalType: number
        required: true
      - name: currency
        logicalType: string
        description: ISO 4217 code, for example EUR.
      - name: settled_on
        logicalType: date
`;

const SAMPLE_JSON = {
  apiVersion: "v3.1.0",
  kind: "DataContract",
  id: "urn:acme:payments:ledger:settlements",
  name: "Settlements",
  version: "0.1.0",
  status: "draft",
  domain: "payments",
  description: {
    purpose:
      "Daily card settlements per merchant, used by finance reconciliation.",
  },
  team: { name: "ledger" },
  schema: [
    {
      name: "settlements",
      physicalType: "table",
      properties: [
        { name: "settlement_id", logicalType: "string", required: true },
        { name: "amount", logicalType: "number", required: true },
      ],
    },
  ],
};

test("design screenshots of contract authoring", async ({ page }, info) => {
  test.setTimeout(180_000);
  const api = await adminApi();
  let ledger: Folder | undefined;
  let orders: { id: string } | undefined;
  let draftId: string | undefined;
  try {
    const folders = await api.get<Page_<Folder>>("identity/folders?limit=100");
    ledger = folders.items.find((f) => f.path === "acme/payments/ledger");
    if (ledger) {
      const contracts = await api.get<Page_<{ id: string }>>(
        `contracts/contracts?folder_id=${ledger.id}&odcs_id=urn:acme:ledger:orders`,
      );
      orders = contracts.items[0];
    }
    if (orders) {
      const drafts = await api.get<Page_<{ id: string }>>(
        `contracts/contracts/${orders.id}/drafts`,
      );
      draftId = drafts.items[0]?.id;
    }
  } finally {
    await api.dispose();
  }
  test.skip(
    ledger === undefined,
    "demo folder acme/payments/ledger is missing",
  );

  // Tall enough for the whole form and the findings, so no full-page capture is needed (it would
  // end the fixed sidebar halfway down).
  await page.setViewportSize({ width: 1440, height: 1200 });
  await signIn(page);
  const shot = (name: string) =>
    page.screenshot({
      path: `test-results/design/${name}-${info.project.name}.png`,
      fullPage: false,
    });

  await page.goto(`/contracts/new?folder=${ledger?.id ?? ""}`);
  await expect(
    page.getByRole("heading", { level: 1, name: "New contract" }),
  ).toBeVisible();
  await page.getByLabel("Blank document").check();
  const editor = page.locator(".monaco-editor").first();
  await expect(editor).toBeVisible({ timeout: 15_000 });
  await pasteIntoEditor(page, SAMPLE_YAML);
  await page.keyboard.press("ControlOrMeta+Home");
  // Text only the pasted sample has: the blank template also contains "apiVersion".
  await expect(editor).toContainText("urn:acme:payments:ledger:settlements");
  // Leave the editor by clicking the page heading: a click in the top-left corner would land on the
  // hidden skip link and show it in the screenshot.
  await page.getByRole("heading", { level: 1 }).first().click();
  await shot("new-contract-yaml");

  await page.getByLabel("Format").selectOption("json");
  await expect(editor).toContainText('"apiVersion"');
  await pasteIntoEditor(page, `${JSON.stringify(SAMPLE_JSON, null, 2)}\n`);
  await page.keyboard.press("ControlOrMeta+Home");
  await expect(editor).toContainText("Settlements");
  // Leave the editor by clicking the page heading: a click in the top-left corner would land on the
  // hidden skip link and show it in the screenshot.
  await page.getByRole("heading", { level: 1 }).first().click();
  await shot("new-contract-json");

  if (orders && draftId) {
    await page.goto(`/contracts/${orders.id}/drafts/${draftId}`);
    await expect(page.locator(".monaco-editor").first()).toBeVisible({
      timeout: 15_000,
    });
    const validate = page.getByRole("button", { name: "Validate draft" });
    if (await validate.isEnabled()) {
      await validate.click();
      await page.waitForLoadState("networkidle").catch(() => undefined);
      await expect(page.locator("[aria-busy='true']"))
        .toHaveCount(0, { timeout: 15_000 })
        .catch(() => undefined);
    }
    await shot("draft-editor");
  }
});
