// Layout audit: every route in `layout-coverage.ts` ROUTES and every state reachable from it
// (each dialog, confirm, drawer and menu a page button opens, every in-page tab, the shell modes,
// empty, not-found and validation-error states) is measured by `checkLayout` (see
// layout-helpers.ts for the ten rules) and screenshotted into
// test-results/audit/<project>/<width>/<state>.png for visual review. Routes run at 1440, 1024
// and 390; the state crawl runs at 1440 and 390. Both the light (chromium) and dark
// (chromium-dark) projects run it. The last step asserts coverage: every listed route was
// visited and every listed overlay title was opened.
//
// The crawl clicks page buttons that only open something (dialogs, menus, forms); buttons that
// write directly (save, validate, download, restore...) and every submit are never clicked, and
// an opened overlay is always dismissed with Escape, so the audit leaves the demo data unchanged
// apart from one personal access token it creates (for the show-once dialog) and revokes. States
// that need a click the crawl skips (a validation, Dismiss, a typed form) are opened by hand in
// `explicitStates`.
import { expect, test } from "./fixtures";
import type { Page } from "@playwright/test";
import {
  audit as auditState,
  crawl as crawlPage,
  dismiss,
  nameOfOverlay,
  newContext,
  settle,
  visitAndAudit as visitPage,
  WIDTHS,
  type Width,
} from "./layout-crawl";
import { OVERLAYS, ROUTES } from "./layout-coverage";
import {
  adminApi,
  findDemo,
  resetMailSetup,
  saveSmtpSetup,
  signIn,
  type Demo,
} from "./journey-helpers";
import {
  ensurePersonas,
  LEDGER_EDITOR,
  LEDGER_SUBSCRIBER,
  signInAs,
} from "./personas";

let demo: Demo;
const ctx = newContext("audit");
const opened = ctx.opened;
const visited = new Set<string>();

// The shared crawl (layout-crawl.ts) bound to this audit's context.
const audit = (page: Page, width: Width, label: string, fullPage = true) =>
  auditState(ctx, page, width, label, fullPage);
const visitAndAudit = (page: Page, width: Width, url: string) =>
  visitPage(ctx, page, width, url);
const crawl = (page: Page, width: Width, url: string) =>
  crawlPage(ctx, page, width, url);

test.use({
  actionTimeout: 10_000,
  navigationTimeout: 30_000,
  reducedMotion: "reduce",
});

// The Mail tab is audited with a stored setup that has a 200-character user name: it draws the
// "Reset to default" button (and so its confirmation dialog) and measures long stored values. The
// setup is cleared again when the audit ends.
const LONG_MAIL_USERNAME = "m".repeat(200);

test.beforeAll(async () => {
  const api = await adminApi();
  try {
    demo = await findDemo(api);
    await ensurePersonas(api);
    await saveSmtpSetup(api, LONG_MAIL_USERNAME);
  } finally {
    await api.dispose();
  }
});

test.afterAll(async () => {
  const api = await adminApi();
  try {
    await resetMailSetup(api);
  } finally {
    await api.dispose();
  }
});

/** A DNS name of 253 characters: four labels of 63 characters (the longest a name can have). */
function longHost(): string {
  const label = (c: string) => c.repeat(63);
  return [label("a"), label("b"), label("c"), "d".repeat(61)].join(".");
}

function allUrls(): { route: string; url: string }[] {
  const out: { route: string; url: string }[] = [];
  for (const [route, make] of Object.entries(ROUTES)) {
    const urls = make(demo);
    for (const url of urls) {
      expect
        .soft(url, `${route}: the demo data has no record for it`)
        .toBeTruthy();
      if (url) out.push({ route, url });
    }
  }
  return out;
}

async function explicitStates(page: Page, width: Width): Promise<void> {
  // /contracts/new: every source option, the upload picker and an invalid submit.
  const newUrl = `/contracts/new?folder=${demo.ledger.id}`;
  await page.goto(newUrl);
  await settle(page);
  const radios = page.locator("main input[type=radio]");
  const count = await radios.count();
  for (let i = 0; i < count; i++) {
    const radio = radios.nth(i);
    const label = await radio.evaluate((el) =>
      (el.closest("label")?.textContent ?? el.getAttribute("aria-label") ?? "")
        .replace(/\s+/g, " ")
        .trim()
        .slice(0, 40),
    );
    await radio.check({ force: true });
    await audit(page, width, `${newUrl} source ${label}`);
  }
  await radios.first().check({ force: true });
  const nameField = page.getByLabel("Name", { exact: true });
  if (await nameField.isVisible().catch(() => false)) await nameField.fill("");
  const odcs = page.getByLabel("ODCS id");
  if (await odcs.isVisible().catch(() => false)) await odcs.fill("");
  await page.getByRole("button", { name: "Create contract" }).click();
  await audit(page, width, `${newUrl} invalid submit`);

  // Create folder dialog with an empty name submitted (field error).
  await page.goto(`/folders/${demo.payments.id}`);
  await settle(page);
  await page.getByRole("button", { name: "Create team" }).first().click();
  const createTeam = page.getByRole("dialog", { name: "Create team" });
  await createTeam.getByRole("button", { name: "Create team" }).click();
  await audit(page, width, "create team invalid submit", false);
  await dismiss(page);

  // Create user dialog submitted empty.
  await page.goto("/admin/users");
  await settle(page);
  await page.getByRole("button", { name: "New" }).first().click();
  await page.getByRole("menuitem", { name: "Create local user" }).click();
  const createUser = page.getByRole("dialog", { name: "Create local user" });
  await createUser.getByRole("button", { name: "Create local user" }).click();
  await audit(page, width, "create user invalid submit", false);
  await dismiss(page);

  // The show-once secret: a personal access token, created and revoked.
  await page.goto("/account/tokens");
  await settle(page);
  const tokenName = `layout-${Date.now().toString(36)}`;
  await page.getByRole("button", { name: "Create token" }).click();
  const createToken = page.getByRole("dialog", { name: "Create token" });
  await createToken.getByLabel("Name").fill(tokenName);
  await createToken.getByRole("button", { name: "Create token" }).click();
  const reveal = page.getByRole("dialog", { name: /^Your new / });
  await expect(reveal).toBeVisible();
  opened.add(await nameOfOverlay(reveal));
  await audit(page, width, "secret reveal dialog", false);
  await reveal.getByLabel(/^I have stored this /).check();
  await audit(page, width, "secret reveal dialog acknowledged", false);
  await reveal.getByRole("button", { name: /^Close after storing / }).click();
  await expect(reveal).toBeHidden();
  const row = page.getByRole("row", { name: new RegExp(tokenName) });
  // On a stack that also holds the volume dataset the admin has over a hundred tokens: the new
  // one may sit on a later page of the list.
  for (
    let i = 0;
    i < 8 &&
    !(await row
      .first()
      .isVisible()
      .catch(() => false));
    i++
  ) {
    const more = page.getByRole("button", { name: /^Load more/ }).first();
    if (!(await more.isVisible().catch(() => false))) break;
    await more.click();
    await settle(page);
  }
  await row.getByRole("button", { name: /^Revoke/ }).click();
  const revoke = page.getByRole("alertdialog");
  const confirmText = revoke.getByRole("textbox");
  if (await confirmText.count()) await confirmText.fill(tokenName);
  await audit(page, width, "revoke token confirm filled", false);
  await revoke.getByRole("button", { name: `Revoke ${tokenName}` }).click();
  await expect(revoke).toBeHidden();

  // The account menu in the shell.
  await page.goto("/");
  await settle(page);
  if (width === "phone") {
    await page.getByRole("button", { name: "Open navigation" }).click();
    const drawer = page.getByRole("dialog", { name: "Navigation" });
    await expect(drawer).toBeVisible();
    opened.add("Navigation");
    await audit(page, width, "navigation drawer", false);
    await dismiss(page);
  }
  // The rail's avatar at 1440, the top bar's at 390 (the other one is hidden by CSS).
  const account = page
    .getByRole("button", { name: /account menu/i })
    .filter({ visible: true })
    .first();
  await account.click();
  await expect(page.getByRole("menu")).toBeVisible();
  opened.add("menu account");
  await audit(page, width, "account menu", false);
  // "Versions" from the account menu (also the rail's info button at 1440).
  await page.getByRole("menuitem", { name: "Versions" }).click();
  const versions = page.getByRole("dialog", { name: "Versions" });
  await expect(versions).toBeVisible();
  await expect(
    versions.getByRole("rowheader", { name: "API docs" }),
  ).toBeVisible();
  await expect(versions.getByText("Loading…")).toHaveCount(0);
  opened.add("Versions");
  await audit(page, width, "versions dialog", false);
  await dismiss(page);

  // The Mail tab with long values, then its reset confirmation. The crawl never presses "Reset to
  // default" (it writes), and the button is drawn only once a mail setup is stored (the audit
  // stores one in beforeAll), so this opens the dialog by hand and leaves it unanswered (Escape),
  // which changes nothing.
  await page.goto("/admin/settings?tab=mail");
  await settle(page);
  // A 253-character host typed into the form (not saved: a host must resolve to be stored) is
  // measured with the stored 200-character user name, and the secret control asks for the
  // password again because the destination changed.
  await page.getByLabel("Host", { exact: true }).fill(longHost());
  // Typing scrolled the field into view; measure from the top (the phone's sticky top bar would
  // sit over the scrolled controls, which R10 reports as an overlap).
  await page.evaluate(() => {
    window.scrollTo(0, 0);
    document.getElementById("main-content")?.scrollTo(0, 0);
  });
  await audit(page, width, "/admin/settings?tab=mail long host typed");
  await page.goto("/admin/settings?tab=mail");
  await settle(page);
  const resetMail = page.getByRole("button", { name: "Reset to default" });
  await expect(resetMail).toBeVisible();
  await resetMail.click();
  const confirmReset = page.getByRole("alertdialog", {
    name: "Reset mail to default?",
  });
  await expect(confirmReset).toBeVisible();
  opened.add(await nameOfOverlay(confirmReset));
  await audit(page, width, "mail reset confirm", false);
  await dismiss(page);

  // The term form: its leave confirmation (a typed name, then "Discard proposal", left unanswered)
  // and a submit with every required field empty (the summary and the field errors).
  await page.goto("/glossary/terms/new");
  await settle(page);
  const termName = page.getByLabel("Name", { exact: true });
  await termName.fill("Layout probe");
  await page.getByRole("button", { name: "Discard proposal" }).click();
  const leave = page.getByRole("dialog", { name: "Leave without submitting?" });
  await expect(leave).toBeVisible();
  opened.add(await nameOfOverlay(leave));
  await audit(page, width, "term form leave confirm", false);
  await dismiss(page);
  await termName.fill("");
  await page.getByRole("button", { name: "Submit for review" }).click();
  await expect(page.getByText(/^Fix \d+ fields to submit$/)).toBeVisible();
  await page.evaluate(() => {
    window.scrollTo(0, 0);
    document.getElementById("main-content")?.scrollTo(0, 0);
  });
  await audit(page, width, "/glossary/terms/new invalid submit");

  // Import terms: "Check file" with nothing chosen (the field errors), then a real dry run of a
  // file with row errors and a near-duplicate warning (a dry run writes nothing). Below 768px the
  // action sits in the header's More actions menu.
  await page.goto("/glossary/terms");
  await settle(page);
  if (width === "phone") {
    await page.getByRole("button", { name: "More actions" }).click();
    await page.getByRole("menuitem", { name: "Import terms" }).click();
  } else {
    await page.getByRole("button", { name: "Import terms" }).click();
  }
  const importDialog = page.getByRole("dialog", { name: "Import terms" });
  await expect(importDialog).toBeVisible();
  opened.add(await nameOfOverlay(importDialog));
  await importDialog.getByRole("button", { name: "Check file" }).click();
  await expect(
    importDialog.getByText("Choose a CSV or JSON file."),
  ).toBeVisible();
  await audit(page, width, "import terms required", false);
  await importDialog
    .getByRole("combobox", { name: "Scope folder" })
    .selectOption(demo.acme.id);
  await importDialog.getByLabel("CSV or JSON file").setInputFiles({
    name: "layout-probe.csv",
    mimeType: "text/csv",
    buffer: Buffer.from(
      [
        "name,meaning,logical_type,classification,pii,owner",
        "Layout probe term with a long name that wraps in the table,A probe.,string,internal,no,no-such-owner-anywhere",
        "Layout probe count,A probe.,decimal,internal,maybe,no-such-owner-anywhere",
        `${demo.term.name} code,A probe.,string,internal,no,no-such-owner-anywhere`,
      ].join("\n"),
    ),
  });
  await importDialog.getByRole("button", { name: "Check file" }).click();
  await expect(importDialog.getByText(/rows? ready · /)).toBeVisible();
  await expect(
    importDialog.getByRole("table", { name: "Rows with errors" }),
  ).toBeVisible();
  await audit(page, width, "import terms checked with errors", false);
  await dismiss(page);

  // Add abbreviation submitted with values it refuses (the field errors); nothing is sent.
  await page.goto(`/glossary/abbreviations?org=${demo.acme.id}`);
  await settle(page);
  await page.getByRole("button", { name: "Add abbreviation" }).click();
  const addAbbreviation = page.getByRole("dialog", {
    name: "Add abbreviation",
  });
  await expect(addAbbreviation).toBeVisible();
  opened.add(await nameOfOverlay(addAbbreviation));
  await addAbbreviation.getByLabel("Abbreviation").fill("Not Valid!");
  await addAbbreviation.getByLabel("Stands for").fill("two words");
  await addAbbreviation
    .getByRole("button", { name: "Add abbreviation" })
    .click();
  await expect(
    addAbbreviation.getByText(/^Use 1 to 12 lowercase letters or digits/),
  ).toBeVisible();
  await audit(page, width, "add abbreviation invalid", false);
  await dismiss(page);

  // The draft editor's Glossary panel (a drawer at 390, an aside at 1440) and its "Propose
  // missing term" dialog, left unanswered (Escape), which changes nothing.
  if (demo.draftId) {
    await page.goto(`/contracts/${demo.orders.id}/drafts/${demo.draftId}`);
    await settle(page);
    await page
      .locator("main")
      .getByRole("button", { name: "Glossary", exact: true })
      .first()
      .click();
    const drawer = page.getByRole("dialog", { name: "Glossary" });
    if (width === "phone") {
      await expect(drawer).toBeVisible();
      opened.add(await nameOfOverlay(drawer));
    }
    await audit(page, width, "draft editor glossary panel", false);
    await page
      .getByRole("button", { name: "Propose missing term" })
      .filter({ visible: true })
      .first()
      .click();
    const propose = page.getByRole("dialog", { name: "Propose a term" });
    await expect(propose).toBeVisible();
    opened.add(await nameOfOverlay(propose));
    await audit(page, width, "propose a term dialog", false);
    await dismiss(page);
  }

  // The demo "Disputes" draft validated (a validation changes nothing): its unbound customer_id
  // gets a glossary binding finding, whose "Mark intentionally not bound" opens the reason dialog,
  // left unanswered (Escape), so the buffer stays as stored.
  if (demo.disputesDraft) {
    const { contractId, draftId } = demo.disputesDraft;
    await page.goto(`/contracts/${contractId}/drafts/${draftId}`);
    await settle(page);
    await page
      .getByRole("toolbar", { name: "Draft actions" })
      .getByRole("button", { name: "Validate draft" })
      .click();
    const markNotBound = page
      .getByRole("button", { name: "Mark intentionally not bound" })
      .first();
    await expect(markNotBound).toBeVisible();
    await page.evaluate(() => {
      window.scrollTo(0, 0);
      document.getElementById("main-content")?.scrollTo(0, 0);
    });
    await audit(page, width, "draft validated with a glossary binding finding");
    await markNotBound.click();
    const optOut = page.getByRole("dialog", {
      name: "Mark column intentionally not bound",
    });
    await expect(optOut).toBeVisible();
    opened.add(await nameOfOverlay(optOut));
    await audit(page, width, "mark column not bound dialog", false);
    await dismiss(page);
  }

  // The demo candidate's decisions: Promote (the term form, prefilled), Merge into (a search of
  // the other open candidate) and Dismiss (a required reason). The crawl never presses Dismiss,
  // and each dialog is left unanswered (Escape), which changes nothing.
  if (demo.candidate) {
    const candidateUrl = `/glossary/candidates/${demo.candidate.id}`;
    const decisions = page.getByRole("group", { name: "Candidate actions" });
    for (const [button, title, label] of [
      [
        /^Promote/,
        /^Promote .+ to a proposed term$/,
        "promote candidate dialog",
      ],
      [
        /^Merge into/,
        /^Merge .+ into another candidate$/,
        "merge candidate dialog",
      ],
      [/^Dismiss$/, /^Dismiss .+\?$/, "dismiss candidate dialog"],
    ] as const) {
      await page.goto(candidateUrl);
      await settle(page);
      await decisions.getByRole("button", { name: button }).click();
      const dialog = page.getByRole("dialog", { name: title });
      await expect(dialog).toBeVisible();
      opened.add(await nameOfOverlay(dialog));
      await audit(page, width, label, false);
      await dismiss(page);
    }
  }

  // The audit event drawer.
  await page.goto("/audit");
  await settle(page);
  await page
    .getByRole("table")
    .locator("tbody tr")
    .first()
    .getByRole("button")
    .first()
    .click();
  const drawer = page.getByRole("dialog").last();
  await expect(drawer).toBeVisible();
  opened.add(await nameOfOverlay(drawer));
  await audit(page, width, "audit event drawer", false);
  await dismiss(page);

  // Effective access with the details open, one area row expanded and the technical permission
  // names shown (folder Access tab and home).
  for (const url of [`/folders/${demo.ledger.id}/access`, "/"]) {
    await page.goto(url);
    await settle(page);
    const details = page.getByText("See details", { exact: true });
    if (await details.count()) await details.first().click();
    await page
      .getByRole("table", { name: /^What you can do/ })
      .first()
      .getByRole("button")
      .first()
      .click();
    await page.getByText("Show technical permission names").first().click();
    await audit(page, width, `${url} access details`);
  }

  // The /folders navigator with every row expanded (kind badges, counts, row actions).
  await page.goto("/folders");
  await settle(page);
  const tree = page.getByRole("treegrid", { name: "All folders" });
  for (let i = 0; i < 4; i++) {
    const closed = tree.locator("[role=row][aria-expanded=false]");
    const n = await closed.count();
    for (let j = 0; j < n; j++)
      await closed.first().locator("[data-tree-toggle]").click();
  }
  // Each toggle click scrolls its row into view; with many folders (a warm stack) the phone
  // layout's sticky top bar then sits over scrolled rows, which R10 would report as an overlap.
  // Measure the expanded tree from the top of the page.
  await page.evaluate(() => {
    window.scrollTo(0, 0);
    document.getElementById("main-content")?.scrollTo(0, 0);
  });
  await settle(page);
  await audit(page, width, "/folders expanded");

  // The same navigator with "Show contracts in tree" on and every folder expanded: contract rows
  // (name, then the lifecycle badge and version, wrapped under the name at 390, and the open
  // action) beside the folder rows.
  await page.goto("/folders?contracts=true");
  await settle(page);
  for (let i = 0; i < 4; i++) {
    const closed = tree.locator("[role=row][aria-expanded=false]");
    const n = await closed.count();
    for (let j = 0; j < n; j++)
      await closed.first().locator("[data-tree-toggle]").click();
  }
  await expect(page.locator("[aria-busy='true']")).toHaveCount(0);
  await page.evaluate(() => {
    window.scrollTo(0, 0);
    document.getElementById("main-content")?.scrollTo(0, 0);
  });
  await settle(page);
  await audit(page, width, "/folders?contracts=true expanded");

  // Review overdue with rows, and Home with every glossary task card. A live stack cannot hold a
  // past review date, and the demo admin has no decided proposal from someone else, so the overdue
  // list and the decision notices are answered in the browser with the demo term (the review
  // queue stays live: the demo change to Order total waits). The crawl opens the row's confirm
  // dialog and menu and never submits.
  const overdueRow = {
    term_id: demo.term.id,
    name: demo.term.name,
    folder_id: demo.acme.id,
    version: "1.1",
    owner: { type: "local_group", id: "0d6f3b8e-5f3a-4c1e-9a77-2b1c4d5e6f70" },
    review_by: "2026-01-31",
    days_overdue: 120,
    is_owner: true,
    last_confirmed_at: null,
    last_confirmed_by: null,
  };
  await page.route("**/api/v1/glossary/overdue?*", (route) =>
    route.fulfill({ json: { items: [overdueRow], next_cursor: null } }),
  );
  await page.route("**/api/v1/glossary/notices?*", (route) =>
    route.fulfill({
      json: {
        items: [
          {
            version_id: demo.proposal,
            term_id: demo.term.id,
            name: demo.term.name,
            version: "1.1",
            folder_id: demo.acme.id,
            outcome: "rejected",
            decided_by: "local:00000000-0000-4000-8000-000000000001",
            decided_at: "2026-11-30T11:00:00Z",
            reason:
              "Say which systems use this identifier, and add the CRM spelling as a synonym.",
          },
        ],
        next_cursor: null,
      },
    }),
  );
  try {
    await page.goto("/glossary/overdue");
    await settle(page);
    await audit(page, width, "/glossary/overdue with rows");
    await crawl(page, width, "/glossary/overdue");
    await page.goto("/");
    await settle(page);
    await audit(page, width, "home with glossary tasks");
  } finally {
    await page.unroute("**/api/v1/glossary/overdue?*");
    await page.unroute("**/api/v1/glossary/notices?*");
  }

  // Not found.
  await page.goto("/contracts/00000000-0000-4000-8000-000000000000");
  await audit(page, width, "contract not found");
  await page.goto("/no-such-page");
  await audit(page, width, "unknown url");
}

test.describe("layout audit", () => {
  test("every route, signed out and signed in, at 1440, 1024 and 390", async ({
    page,
  }) => {
    test.setTimeout(30 * 60_000);
    for (const width of Object.keys(WIDTHS) as Width[]) {
      await page.setViewportSize({ width: WIDTHS[width], height: 900 });
      await page.context().clearCookies();
      await page.goto("/signin");
      await audit(page, width, "/signin");
      await signIn(page);
      for (const { route, url } of allUrls()) {
        await visitAndAudit(page, width, url);
        visited.add(route);
      }
    }
    for (const route of Object.keys(ROUTES))
      expect.soft(visited.has(route), `route ${route} was audited`).toBe(true);
  });

  test("every dialog, menu, drawer, tab and form state at 1440 and 390", async ({
    page,
  }) => {
    test.setTimeout(60 * 60_000);
    for (const width of ["desktop", "phone"] as Width[]) {
      await page.setViewportSize({ width: WIDTHS[width], height: 900 });
      await page.context().clearCookies();
      await signIn(page);
      for (const { url } of allUrls()) {
        await page.goto(url);
        await settle(page);
        await crawl(page, width, url);
      }
      await explicitStates(page, width);
    }
    console.log(`overlays opened:\n${[...opened].sort().join("\n")}`);
    for (const [file, patterns] of Object.entries(OVERLAYS)) {
      for (const pattern of patterns) {
        expect
          .soft(
            [...opened].some((t) => pattern.test(t)),
            `${file}: an overlay titled ${String(pattern)} was opened and audited`,
          )
          .toBe(true);
      }
    }
  });

  // Non-admin personas: the Team editor of Ledger and a consumer (subscriber) see fewer areas
  // and collapsed access details; their pages must hold the same layout rules.
  for (const [prefix, persona] of [
    ["editor", LEDGER_EDITOR],
    ["subscriber", LEDGER_SUBSCRIBER],
  ] as const) {
    test(`the ${prefix} persona's pages at 1440, 1024 and 390`, async ({
      page,
    }) => {
      test.setTimeout(10 * 60_000);
      const folder = `/folders/${demo.ledger.id}`;
      for (const width of Object.keys(WIDTHS) as Width[]) {
        await page.setViewportSize({ width: WIDTHS[width], height: 900 });
        await page.context().clearCookies();
        await signInAs(page, persona);
        await audit(page, width, `${prefix} home`);
        await page.getByText("See details").first().click();
        await audit(page, width, `${prefix} home access details`);
        for (const url of [
          folder,
          `${folder}/contracts`,
          `${folder}/templates`,
          `${folder}/rule-sets`,
          `${folder}/cards`,
          `/contracts/${demo.orders.id}`,
          `/contracts/${demo.orders.id}/document`,
          `/contracts/${demo.orders.id}/versions`,
          "/rule-sets",
          "/cards",
        ]) {
          await page.goto(url);
          await audit(page, width, `${prefix} ${url}`);
        }
        await page.goto(`${folder}/access`);
        await audit(page, width, `${prefix} ledger access`);
        await page.getByText("See details").first().click();
        await audit(page, width, `${prefix} ledger access details`);
      }
    });
  }

  test("the shell's collapsed rail panel and phone drawer", async ({
    page,
  }) => {
    test.setTimeout(5 * 60_000);
    await page.setViewportSize({ width: 1024, height: 800 });
    await signIn(page);
    await page.goto(`/folders/${demo.ledger.id}`);
    await audit(page, "laptop", "shell panel open");
    await page.getByRole("button", { name: "Collapse navigation" }).click();
    await audit(page, "laptop", "shell panel collapsed");
    await page.goto("/contracts");
    await audit(page, "laptop", "shell panel collapsed contracts");
    await page.getByRole("button", { name: "Expand navigation" }).click();
    await audit(page, "laptop", "shell panel expanded again");
    await page.setViewportSize({ width: 390, height: 800 });
    await page.goto(`/folders/${demo.ledger.id}`);
    await audit(page, "phone", "shell top bar");
    await page.getByRole("button", { name: "Open navigation" }).click();
    await expect(
      page.getByRole("dialog", { name: "Navigation" }),
    ).toBeVisible();
    await audit(page, "phone", "shell drawer open", false);
  });
});
