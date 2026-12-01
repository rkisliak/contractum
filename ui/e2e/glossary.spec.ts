// The Glossary in a real browser as the people who use it (Phase 20, roadmap criterion 5), against
// the compose stack with no mocks. In order, on one run token:
//   1. The Ledger Team editor finds "Customer ID" from a typo, proposes a term with every core
//      field and sees it in My proposals as Proposed; no Review queue and no Import terms.
//   2. The Acme Data steward sees the Review queue pill, proposes a similar term of its own (the
//      form warns about the editor's), approves the editor's proposal from the review page with the
//      default review date, sees it approved, finds its own proposal blocked ("another data steward
//      must approve it", no buttons) and withdraws it.
//   3. The Ledger Team reader sees the company-wide and the Acme terms, never the Fraud Team's, and
//      no Propose term action.
//   4. The Global admin approves its own proposal with "Approve and flag" and sees Self-approved in
//      Versions.
// Every page is checked like the journeys: h1, no ProblemAlert, no console, page or API error, axe.
// What the run proposed is deprecated, withdrawn or rejected afterwards through the API, so the
// demo glossary does not fill up with "Journey ..." terms.
import type { Page } from "@playwright/test";
import { expect, test } from "./fixtures";
import {
  adminApi,
  escapeRegExp,
  expectCleanPage,
  findDemo,
  IssueCollector,
  signIn,
  visit,
  type Api,
  type Demo,
} from "./journey-helpers";
import {
  ACME_STEWARD,
  ensurePersonas,
  LEDGER_EDITOR,
  LEDGER_READER,
  signInAs,
} from "./personas";
import { DEMO_ROOT_TERM, DEMO_SIBLING_TERM } from "./demo-seed";

/** Every term this spec proposes starts with this prefix (the cleanup finds them by it). */
const PREFIX = "Journey ";

/** Letters only: name keys and trigram search treat every run alike. */
function letters(length: number): string {
  return Array.from({ length }, () =>
    String.fromCharCode(97 + Math.floor(Math.random() * 26)),
  ).join("");
}

const run = letters(6);
const EDITOR_TERM = `${PREFIX}settlement batch ${run}`;
const STEWARD_TERM = `${PREFIX}settlement batches ${run}`;
const ADMIN_TERM = `${PREFIX}settlement window ${run}`;

let demo: Demo;
/** The editor's term page, recorded when the editor submits it. */
let editorTermUrl = "";

test.use({ actionTimeout: 15_000, navigationTimeout: 30_000 });

type TermRow = { id: string; name: string; state: string };
type TermDetail = {
  id: string;
  state: string;
  pending_proposal: { version_id: string } | null;
};

async function termsNamed(api: Api, folderId: string): Promise<TermRow[]> {
  const out: TermRow[] = [];
  let cursor: string | null | undefined = null;
  do {
    const page: { items: TermRow[]; next_cursor?: string | null } =
      await api.get(
        `glossary/terms?folder_id=${folderId}&state=any&q=${encodeURIComponent(PREFIX.trim())}&limit=100${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ""}`,
      );
    out.push(...page.items.filter((t) => t.name.startsWith(PREFIX)));
    cursor = page.next_cursor;
  } while (cursor);
  return out;
}

/**
 * Ends every "Journey ..." term in Ledger: an approved one is deprecated, a waiting proposal is
 * rejected (only its proposer may withdraw it), and the admin's decision notices are dismissed.
 */
async function cleanupJourneyTerms(): Promise<void> {
  const api = await adminApi();
  try {
    const ledger =
      (demo as Demo | undefined)?.ledger.id ?? (await findDemo(api)).ledger.id;
    for (const row of await termsNamed(api, ledger)) {
      const term = await api.get<TermDetail>(`glossary/terms/${row.id}`);
      const pending = term.pending_proposal?.version_id;
      if (pending)
        await api.post(`glossary/proposals/${pending}/reject`, {
          reason: "Left over by the browser journey.",
        });
      if (term.state === "approved")
        await api.post(`glossary/terms/${row.id}/deprecate`);
    }
    const notices = await api.get<{
      items: { version_id: string; name: string }[];
    }>("glossary/notices");
    for (const notice of notices.items)
      if (notice.name.startsWith(PREFIX))
        await api.post(`glossary/notices/${notice.version_id}/dismiss`);
  } finally {
    await api.dispose();
  }
}

test.beforeAll(async () => {
  const api = await adminApi();
  try {
    demo = await findDemo(api);
    await ensurePersonas(api, [LEDGER_EDITOR, LEDGER_READER, ACME_STEWARD]);
  } finally {
    await api.dispose();
  }
  await cleanupJourneyTerms();
});

test.afterAll(cleanupJourneyTerms);

/** The pending version id of a term, read as admin. */
async function pendingVersion(termName: string): Promise<string> {
  const api = await adminApi();
  try {
    const [row] = (await termsNamed(api, demo.ledger.id)).filter(
      (t) => t.name === termName,
    );
    if (!row) throw new Error(`term ${termName} not found`);
    const term = await api.get<TermDetail>(`glossary/terms/${row.id}`);
    const pending = term.pending_proposal?.version_id;
    if (!pending) throw new Error(`term ${termName} has no pending proposal`);
    return pending;
  } finally {
    await api.dispose();
  }
}

/** Clicks "Load more ..." until the row link named `name` shows, then returns it. */
async function rowLink(page: Page, name: string, loadMore: string) {
  const link = page
    .getByRole("main")
    .getByRole("link", { name, exact: true })
    .first();
  for (let i = 0; i < 20; i++) {
    if (await link.isVisible().catch(() => false)) break;
    const more = page.getByRole("button", { name: loadMore });
    if (!(await more.isVisible().catch(() => false))) break;
    await more.click();
    await expect(page.locator("[aria-busy='true']"))
      .toHaveCount(0, { timeout: 15_000 })
      .catch(() => undefined);
  }
  await expect(link).toBeVisible();
  return link;
}

async function search(page: Page, text: string): Promise<void> {
  await page.getByRole("searchbox", { name: "Search terms" }).fill(text);
  await expect(page).toHaveURL(new RegExp(`[?&]q=`));
  await page.waitForLoadState("networkidle").catch(() => undefined);
  await expect(page.locator("[aria-busy='true']"))
    .toHaveCount(0, { timeout: 15_000 })
    .catch(() => undefined);
}

const termLink = (page: Page, name: string) =>
  page
    .getByRole("table", { name: "Terms" })
    .getByRole("link", { name, exact: true });

/** Fills every core field of the propose form; the owner defaults to the signed-in user. */
async function fillTerm(
  page: Page,
  name: string,
  issues: IssueCollector,
): Promise<void> {
  await page.getByRole("textbox", { name: "Name" }).fill(name);
  await page
    .getByRole("textbox", { name: "Meaning" })
    .fill(
      "One run of the nightly job that settles the day's card payments with the acquirer.",
    );
  const synonyms = page.getByRole("textbox", { name: "Synonyms" });
  await synonyms.fill("Settlement run");
  await synonyms.press("Enter");
  const examples = page.getByRole("textbox", { name: "Examples" });
  await examples.fill("SB-2026-001");
  await examples.press("Enter");
  await page
    .getByRole("combobox", { name: "Logical type" })
    .selectOption("string");
  await page.getByRole("textbox", { name: "Format" }).fill("SB-YYYY-NNN");
  await page.getByRole("radio", { name: /^Internal/ }).check();
  await page
    .getByRole("group", { name: "Personal data (PII)" })
    .getByRole("radio", { name: "No", exact: true })
    .check();
  await expect(page.getByRole("combobox", { name: "Owner" })).not.toHaveValue(
    "",
  );
  await expectCleanPage(page, issues, "propose form filled", {
    h1: "Propose a term",
  });
}

async function submitTerm(page: Page, name: string): Promise<void> {
  await page.getByRole("button", { name: "Submit for review" }).click();
  await expect(
    page.getByText(`${name} submitted for review`).first(),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { level: 1, name, exact: true }),
  ).toBeVisible();
}

test.describe.serial("glossary personas", () => {
  test("the Team editor finds a term by a typo, proposes one and sees it in My proposals", async ({
    page,
  }) => {
    test.setTimeout(300_000);
    const issues = new IssueCollector(page);
    await signInAs(page, LEDGER_EDITOR);

    // Glossary from the sidebar: Terms, never the Review queue.
    const nav = page.getByRole("navigation", { name: "Primary" });
    await expect(nav.getByRole("link", { name: /^Review queue/ })).toHaveCount(
      0,
    );
    issues.reset();
    await nav.getByRole("link", { name: "Terms", exact: true }).click();
    await expect(page).toHaveURL(/\/glossary\/terms/);
    await expectCleanPage(page, issues, "glossary from the sidebar", {
      h1: "Glossary",
    });
    const main = page.getByRole("main");
    await expect(
      main.getByRole("button", { name: "Import terms" }),
    ).toHaveCount(0);
    await expect(
      main.getByRole("button", { name: "More actions" }),
    ).toHaveCount(0);
    await expect(
      page
        .getByRole("navigation", { name: "Glossary sections" })
        .getByRole("link", { name: "My proposals" }),
    ).toBeVisible();

    // A typo still finds the Organization's term.
    issues.reset();
    await search(page, "custimer");
    await expect(termLink(page, "Customer ID")).toBeVisible();
    await expectCleanPage(page, issues, "search custimer", { h1: "Glossary" });

    // Propose a term: the only folder the editor may propose in is preselected.
    issues.reset();
    await main.getByRole("link", { name: "Propose term" }).click();
    await expect(
      page.getByRole("heading", { level: 1, name: "Propose a term" }),
    ).toBeVisible();
    await expect(
      page.getByRole("combobox", { name: "Scope folder" }),
    ).toHaveValue(demo.ledger.id);
    await fillTerm(page, EDITOR_TERM, issues);
    issues.reset();
    await submitTerm(page, EDITOR_TERM);
    editorTermUrl = new URL(page.url()).pathname;
    await expect(main.getByText("Proposed").first()).toBeVisible();
    await expectCleanPage(page, issues, "proposed term page", {
      h1: EDITOR_TERM,
    });

    // My proposals lists it as Proposed.
    await visit(page, issues, "/glossary/proposals", { h1: "Glossary" });
    const row = page.getByRole("row", {
      name: new RegExp(escapeRegExp(EDITOR_TERM)),
    });
    await expect(row).toBeVisible();
    await expect(
      row.getByText("Proposed").filter({ visible: true }),
    ).toBeVisible();
    await expect(
      row.getByText("New term").filter({ visible: true }),
    ).toBeVisible();
  });

  test("the Data steward reviews and approves it, and cannot approve its own proposal", async ({
    page,
  }) => {
    test.setTimeout(420_000);
    expect(editorTermUrl, "the editor's term was proposed").not.toBe("");
    const issues = new IssueCollector(page);
    await signInAs(page, ACME_STEWARD);

    // The pill on Review queue counts at least the editor's proposal.
    const nav = page.getByRole("navigation", { name: "Primary" });
    const queue = nav.getByRole("link", {
      name: /^Review queue, \d+\+? waiting$/,
    });
    await expect(queue).toBeVisible({ timeout: 20_000 });
    const queueName = (await queue.getAttribute("aria-label")) ?? "";
    const count = Number(/(\d+)/.exec(queueName)?.[1] ?? "0");
    expect(count, `the pill (${queueName})`).toBeGreaterThanOrEqual(1);

    // The steward proposes a similar term of its own: the form names the editor's proposal.
    await visit(page, issues, `/glossary/terms/new?folder=${demo.ledger.id}`, {
      h1: "Propose a term",
    });
    issues.reset();
    await page.getByRole("textbox", { name: "Name" }).fill(STEWARD_TERM);
    await expect(
      page.getByText("Similar terms already exist", { exact: true }),
    ).toBeVisible({ timeout: 15_000 });
    await expect(
      page.getByRole("main").getByRole("link", {
        name: new RegExp(escapeRegExp(EDITOR_TERM)),
      }),
    ).toBeVisible();
    await fillTerm(page, STEWARD_TERM, issues);
    issues.reset();
    await submitTerm(page, STEWARD_TERM);
    await expectCleanPage(page, issues, "steward's own proposal", {
      h1: STEWARD_TERM,
    });

    // The queue holds the editor's proposal; its review page shows the term and similar terms.
    issues.reset();
    await queue.click();
    await expectCleanPage(page, issues, "review queue", { h1: "Review queue" });
    await (await rowLink(page, EDITOR_TERM, "Load more proposals")).click();
    const reviewTitle = `Review ${EDITOR_TERM}`;
    await expect(
      page.getByRole("heading", { level: 1, name: reviewTitle }),
    ).toBeVisible();
    await expectCleanPage(page, issues, "review page", { h1: reviewTitle });
    const main = page.getByRole("main");
    await expect(
      main.getByRole("heading", { name: "Proposed term" }),
    ).toBeVisible();
    await expect(
      main.getByRole("heading", { name: "Similar terms" }),
    ).toBeVisible();
    await expect(
      main.getByRole("link", { name: new RegExp(escapeRegExp(STEWARD_TERM)) }),
    ).toBeVisible();

    // Approve with the default review date (12 months from today).
    await main.getByRole("button", { name: "Approve version" }).click();
    const dialog = page.getByRole("dialog", {
      name: `Approve ${EDITOR_TERM} 1.0`,
    });
    await expect(dialog).toBeVisible();
    await expect(dialog.getByLabel("Review by")).not.toHaveValue("");
    await expect(
      dialog.getByText("This approval is flagged in the audit log."),
    ).toHaveCount(0);
    await expectCleanPage(page, issues, "approve dialog", {
      h1: reviewTitle,
      dialog: true,
    });
    issues.reset();
    await dialog.getByRole("button", { name: "Approve version" }).click();
    await expect(
      page.getByText(`${EDITOR_TERM} 1.0 approved`).first(),
    ).toBeVisible();
    await expect(dialog).toBeHidden();
    await expect(page).toHaveURL(/\/glossary\/review$/);
    await expectCleanPage(page, issues, "back to the queue", {
      h1: "Review queue",
    });

    // The term is approved now.
    await visit(page, issues, editorTermUrl, { h1: EDITOR_TERM });
    await expect(main.getByText("Approved").first()).toBeVisible();
    await expect(main.getByText("Version 1.0").first()).toBeVisible();

    // Its own proposal: a direct link shows why it cannot decide, with no decision buttons.
    const own = await pendingVersion(STEWARD_TERM);
    await visit(page, issues, `/glossary/review/${own}`, {
      h1: `Review ${STEWARD_TERM}`,
    });
    await expect(
      main.getByText(
        "You proposed this change, so another data steward must approve it.",
      ),
    ).toBeVisible();
    for (const name of [
      "Approve version",
      "Approve and flag",
      "Reject proposal",
    ])
      await expect(main.getByRole("button", { name })).toHaveCount(0);

    // It withdraws its own proposal from My proposals.
    await visit(page, issues, "/glossary/proposals", { h1: "Glossary" });
    await main
      .getByRole("button", { name: `Actions for ${STEWARD_TERM}` })
      .click();
    await page.getByRole("menuitem", { name: "Withdraw proposal" }).click();
    const withdraw = page.getByRole("alertdialog", {
      name: `Withdraw the proposal for ${STEWARD_TERM}?`,
    });
    await expect(withdraw).toBeVisible();
    await expectCleanPage(page, issues, "withdraw confirmation", {
      h1: "Glossary",
      dialog: true,
    });
    issues.reset();
    await withdraw.getByRole("button", { name: "Withdraw proposal" }).click();
    await expect(page.getByText("Proposal withdrawn").first()).toBeVisible();
    await expect(
      page
        .getByRole("row", { name: new RegExp(escapeRegExp(STEWARD_TERM)) })
        .getByText("Withdrawn")
        .filter({ visible: true }),
    ).toBeVisible();
    await expectCleanPage(page, issues, "withdrawn", { h1: "Glossary" });
  });

  test("the Team reader sees company-wide and Acme terms, never the Fraud Team's", async ({
    page,
  }) => {
    test.setTimeout(300_000);
    const issues = new IssueCollector(page);
    await signInAs(page, LEDGER_READER);
    const nav = page.getByRole("navigation", { name: "Primary" });
    await expect(nav.getByRole("link", { name: /^Review queue/ })).toHaveCount(
      0,
    );
    await visit(page, issues, "/glossary/terms", { h1: "Glossary" });
    const main = page.getByRole("main");
    await expect(main.getByRole("link", { name: "Propose term" })).toHaveCount(
      0,
    );
    await expect(
      main.getByRole("button", { name: "Import terms" }),
    ).toHaveCount(0);
    // Only Terms and Abbreviations: a reader proposes and reviews nothing.
    const tabs = page.getByRole("navigation", { name: "Glossary sections" });
    expect(
      (await tabs.getByRole("link").allInnerTexts()).map((t) => t.trim()),
    ).toEqual(["Terms", "Abbreviations"]);

    // The company-wide term and the Organization's term.
    issues.reset();
    await search(page, DEMO_ROOT_TERM);
    await expect(termLink(page, DEMO_ROOT_TERM)).toBeVisible();
    await expect(
      page
        .getByRole("row", { name: new RegExp(escapeRegExp(DEMO_ROOT_TERM)) })
        .getByText("Company-wide")
        .filter({ visible: true }),
    ).toBeVisible();
    await expectCleanPage(page, issues, "company-wide term", {
      h1: "Glossary",
    });
    issues.reset();
    await search(page, "Customer ID");
    await expect(termLink(page, "Customer ID")).toBeVisible();
    // The editor's approved term in the reader's own Team.
    await search(page, EDITOR_TERM);
    await expect(termLink(page, EDITOR_TERM)).toBeVisible();

    // The sibling Team's term is not listed, by name or by any state.
    issues.reset();
    await search(page, DEMO_SIBLING_TERM);
    await expect(termLink(page, DEMO_SIBLING_TERM)).toHaveCount(0);
    await expect(main.getByText("No terms match these filters.")).toBeVisible();
    await expectCleanPage(page, issues, "sibling term search", {
      h1: "Glossary",
    });

    // Its address answers "not found", never "forbidden".
    const api = await adminApi();
    let fraudTermId: string;
    try {
      const listed = await api.get<{ items: TermRow[] }>(
        `glossary/terms?folder_id=${demo.fraud.id}&q=${encodeURIComponent(DEMO_SIBLING_TERM)}`,
      );
      fraudTermId =
        listed.items.find((t) => t.name === DEMO_SIBLING_TERM)?.id ?? "";
    } finally {
      await api.dispose();
    }
    expect(fraudTermId, "the demo Fraud term").not.toBe("");
    await visit(page, issues, `/glossary/terms/${fraudTermId}`, {
      h1: /.+/,
      allow: [404],
    });
    await expect(
      main.getByText(
        "This item does not exist, or you do not have access to it.",
      ),
    ).toBeVisible();
  });

  test("the Global admin approves its own proposal flagged and sees Self-approved", async ({
    page,
  }) => {
    test.setTimeout(300_000);
    const issues = new IssueCollector(page);
    const api = await adminApi();
    let termId: string;
    let versionId: string;
    try {
      const me = await api.get<{ principal_id: string }>("identity/me");
      const created = await api.post<{
        id: string;
        proposal: { id: string };
      }>(`glossary/folders/${demo.ledger.id}/terms`, {
        name: ADMIN_TERM,
        meaning:
          "The hours of the day in which the acquirer accepts a settlement batch.",
        logical_type: "string",
        classification: "internal",
        pii: false,
        owner: { type: "user", id: me.principal_id },
      });
      termId = created.id;
      versionId = created.proposal.id;
    } finally {
      await api.dispose();
    }
    await signIn(page);
    const reviewTitle = `Review ${ADMIN_TERM}`;
    await visit(page, issues, `/glossary/review/${versionId}`, {
      h1: reviewTitle,
    });
    const main = page.getByRole("main");
    await expect(main.getByText("You proposed this change")).toBeVisible();
    await main.getByRole("button", { name: "Approve and flag" }).click();
    const dialog = page.getByRole("dialog", {
      name: `Approve ${ADMIN_TERM} 1.0`,
    });
    await expect(
      dialog.getByText("This approval is flagged in the audit log."),
    ).toBeVisible();
    await expectCleanPage(page, issues, "flagged approve dialog", {
      h1: reviewTitle,
      dialog: true,
    });
    issues.reset();
    await dialog.getByRole("button", { name: "Approve and flag" }).click();
    await expect(
      page.getByText(`${ADMIN_TERM} 1.0 approved`).first(),
    ).toBeVisible();
    await expect(page).toHaveURL(/\/glossary\/review$/);
    await expectCleanPage(page, issues, "queue after the own approval", {
      h1: "Review queue",
    });

    await visit(page, issues, `/glossary/terms/${termId}/versions`, {
      h1: ADMIN_TERM,
    });
    const row = page.getByRole("row", { name: /^1\.0/ });
    await expect(
      row.getByText("Self-approved").filter({ visible: true }),
    ).toBeVisible();
  });
});
