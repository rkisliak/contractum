// Admin > Settings > Mail against the real stack (Phase 17, plan 17-13): the browser journeys of the
// outgoing mail setup.
//
// 1. A Global admin sets their own email on /account/profile, opens /admin/settings?tab=mail (axe
//    clean in light and dark, no console, page or unexpected API error), saves an SMTP setup for the
//    stack's TLS and password catcher, sends a test email ("Accepted by server", "Sent to <email>"),
//    saves a Microsoft Graph setup whose secret expires in five days (the danger notice shows on
//    /admin/users) and resets to the default through the confirmation dialog. The admin is a
//    dedicated local Global admin (`mail-admin`), so the built-in admin's email and password stay
//    untouched and the test-email quota is the persona's own.
// 2. The Ledger editor (a non-admin) gets NotAvailable on the tab with no settings request, axe
//    clean, and the API refuses the three mail routes with 403.
// 3. An Entra Global admin (Alice, granted for the run and revoked after) finds the tab locked;
//    "Edit mail setup" starts the Microsoft sign-in again (prompt=login, a nonce, max_age=0), the
//    mock shows its sign-in form, and the tab comes back either unlocked or with "Sign-in again was
//    not completed." The mock puts `scp` into the ID token of its browser client, which identity
//    refuses for a re-authentication, so the second is what happens today; the Python e2e
//    (`tests/e2e/test_phase17_mail.py`) proves the success path with a client that has none. The
//    path that ran is recorded as a test annotation and in the log.
//
// The mail catcher itself is on the backend network only (the UI runner is on the edge network), so
// the delivered message is read by the Python e2e, not here. Every mail setup the journeys create is
// reset in beforeAll and afterAll.
import { request } from "@playwright/test";
import { expect, expectNoSeriousA11yViolations, test } from "./fixtures";
import {
  adminApi,
  e2eSecret,
  expectCleanPage,
  IssueCollector,
  MAIL_E2E,
  resetMailSetup,
  type Api,
} from "./journey-helpers";
import {
  ensurePersonas,
  LEDGER_EDITOR,
  signInAs,
  type Persona,
} from "./personas";

const GATEWAY_URL = process.env.DC_UI_E2E_SETUP_URL ?? "https://traefik";
// The fake Graph's seed tenant, the mail app registration it accepts and a mailbox (compose.yaml).
const GRAPH_TENANT = "11111111-2222-4333-8444-555555555555";
const GRAPH_CLIENT_ID = "7c1e5d2a-4b8f-4a36-9e0d-3f2a6b1c8d54";
const GRAPH_MAILBOX = "sender@dev.example";
const ALICE_OID = "a11ce000-0000-4000-8000-000000000001";

/** A dedicated local Global admin: own password, own email, own test-email quota. */
const MAIL_ADMIN: Persona = {
  username: "mail-admin",
  password: "Demo-MailAdmin-2026-pass!",
  displayName: "Mia Mail (global admin)",
  folderPath: "",
  role: "global_admin",
};
const MAIL_ADMIN_EMAIL = "mail-admin@example.test";

test.use({ actionTimeout: 15_000, navigationTimeout: 30_000 });
test.describe.configure({ mode: "serial" });

type Page_<T> = { items: T[]; next_cursor?: string | null };
type Folder = { id: string; kind: string };
type Grant = { id: string; principal_id: string; role: string };

async function listAll<T>(api: Api, path: string): Promise<T[]> {
  const out: T[] = [];
  let cursor: string | null | undefined = null;
  do {
    const sep = path.includes("?") ? "&" : "?";
    const page: Page_<T> = await api.get<Page_<T>>(
      `${path}${sep}limit=100${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ""}`,
    );
    out.push(...page.items);
    cursor = page.next_cursor;
  } while (cursor);
  return out;
}

async function rootId(api: Api): Promise<string> {
  const folders = await listAll<Folder>(api, "identity/folders");
  const root = folders.find((f) => f.kind === "root");
  if (root === undefined) throw new Error("no ROOT folder");
  return root.id;
}

/** Revokes every Global admin grant at ROOT held by `principalId`. */
async function revokeGlobalAdmin(api: Api, principalId: string): Promise<void> {
  const root = await rootId(api);
  const grants = await listAll<Grant>(api, `identity/folders/${root}/grants`);
  for (const grant of grants) {
    if (grant.principal_id === principalId && grant.role === "global_admin") {
      await api.delete(`identity/grants/${grant.id}`);
    }
  }
}

/** Creates the mail admin when absent and makes them Global admin at ROOT (idempotent). */
async function ensureMailAdmin(api: Api): Promise<void> {
  const users = await listAll<{ id: string; username: string }>(
    api,
    "identity/users",
  );
  const user =
    users.find((u) => u.username === MAIL_ADMIN.username) ??
    (await api.post<{ id: string; username: string }>("identity/users", {
      username: MAIL_ADMIN.username,
      password: MAIL_ADMIN.password,
      display_name: MAIL_ADMIN.displayName,
    }));
  const principalId = `local:${user.id}`;
  const root = await rootId(api);
  const grants = await listAll<Grant>(api, `identity/folders/${root}/grants`);
  if (
    grants.some(
      (g) => g.principal_id === principalId && g.role === "global_admin",
    )
  )
    return;
  await api.post(`identity/folders/${root}/grants`, {
    principal_type: "user",
    principal_id: principalId,
    role: "global_admin",
  });
}

async function mailAdminPrincipal(api: Api): Promise<string | null> {
  const users = await listAll<{ id: string; username: string }>(
    api,
    "identity/users",
  );
  const user = users.find((u) => u.username === MAIL_ADMIN.username);
  return user === undefined ? null : `local:${user.id}`;
}

/** Clears the mail admin's own email through the API, so the profile journey starts empty. */
async function clearOwnEmail(): Promise<void> {
  const ctx = await request.newContext({
    baseURL: GATEWAY_URL,
    ignoreHTTPSErrors: true,
  });
  try {
    const login = await ctx.post("/api/v1/identity/auth/login", {
      data: { username: MAIL_ADMIN.username, password: MAIL_ADMIN.password },
    });
    expect(login.ok(), "the mail admin signs in through the API").toBe(true);
    const { access_token } = (await login.json()) as { access_token: string };
    const cleared = await ctx.put("/api/v1/identity/me/email", {
      headers: { Authorization: `Bearer ${access_token}` },
      data: { email: null },
    });
    expect(cleared.ok(), "the mail admin's email is cleared").toBe(true);
  } finally {
    await ctx.dispose();
  }
}

test.beforeAll(async () => {
  const api = await adminApi();
  try {
    await resetMailSetup(api);
    await ensureMailAdmin(api);
  } finally {
    await api.dispose();
  }
  await clearOwnEmail();
});

test.afterAll(async () => {
  const api = await adminApi();
  try {
    await resetMailSetup(api);
    const principal = await mailAdminPrincipal(api);
    if (principal !== null) await revokeGlobalAdmin(api, principal);
  } finally {
    await api.dispose();
  }
});

/** The date `days` from now as `YYYY-MM-DD` on the UTC calendar identity counts days on. */
function utcDateIn(days: number): string {
  return new Date(Date.now() + days * 86_400_000).toISOString().slice(0, 10);
}

test("the Global admin sets an email, saves a setup, sends a test email and resets", async ({
  page,
}) => {
  test.setTimeout(240_000);
  const issues = new IssueCollector(page);
  await signInAs(page, MAIL_ADMIN);

  // The address the test email goes to: the person's own, set on the profile.
  await page.goto("/account/profile");
  await page.getByLabel("Email address").fill(MAIL_ADMIN_EMAIL);
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByText("Email address saved.").first()).toBeVisible();

  // The tab renders cleanly in light and in dark.
  issues.reset();
  await page.goto("/admin/settings?tab=mail");
  await expectCleanPage(page, issues, "/admin/settings?tab=mail", {
    h1: "Settings",
  });
  await page.emulateMedia({ colorScheme: "dark" });
  await expectNoSeriousA11yViolations(page);
  await page.emulateMedia({ colorScheme: "light" });

  // An SMTP setup for the stack's TLS and password catcher, confirmed with the admin's password.
  issues.reset();
  await page.getByLabel("Provider preset").selectOption("custom");
  await page.getByLabel("Host", { exact: true }).fill(MAIL_E2E.host);
  await page.getByLabel("Port", { exact: true }).fill(String(MAIL_E2E.port));
  await page.getByLabel("Encryption").selectOption("starttls");
  await page.getByLabel("Username", { exact: true }).fill(MAIL_E2E.username);
  await page
    .getByLabel("Password", { exact: true })
    .fill(e2eSecret("mailpit_auth_password"));
  await page
    .getByLabel("Your password", { exact: true })
    .fill(MAIL_ADMIN.password);
  await page.getByRole("button", { name: "Save mail settings" }).click();
  await expect(page.getByText("Mail settings saved.").first()).toBeVisible();
  expect(issues.take(), "saving the SMTP setup").toEqual([]);

  // The test email goes to the admin's own address with the saved setup.
  await page.getByRole("button", { name: "Send test email" }).click();
  const dialog = page.getByRole("dialog", { name: "Send a test email" });
  await dialog.getByRole("button", { name: "Send test email" }).click();
  await expect(dialog.getByText("Accepted by server")).toBeVisible();
  await expect(dialog.getByText(`Sent to ${MAIL_ADMIN_EMAIL}`)).toBeVisible();
  await expectNoSeriousA11yViolations(page);
  await dialog.getByRole("button", { name: "Close", exact: true }).click();
  await expect(dialog).toBeHidden();
  expect(issues.take(), "sending the test email").toEqual([]);

  // A Microsoft Graph setup whose client secret expires in five days: the tab and the whole admin
  // area carry the danger notice.
  const title = "Entra client secret expires in 5 days";
  await page
    .getByRole("button", { name: "Microsoft Graph", exact: true })
    .click();
  await page.getByLabel("Tenant ID", { exact: true }).fill(GRAPH_TENANT);
  await page.getByLabel("Client ID", { exact: true }).fill(GRAPH_CLIENT_ID);
  await page
    .getByLabel("Client secret", { exact: true })
    .fill(e2eSecret("mail_graph_client_secret"));
  await page.getByLabel("Client secret expiry").fill(utcDateIn(5));
  await page.getByLabel("Sender mailbox").fill(GRAPH_MAILBOX);
  await page
    .getByLabel("Your password", { exact: true })
    .fill(MAIL_ADMIN.password);
  await page.getByRole("button", { name: "Save mail settings" }).click();
  await expect(page.getByText("Mail settings saved.").first()).toBeVisible();
  await expect(page.getByText(title)).toHaveCount(1);
  expect(issues.take(), "saving the Graph setup").toEqual([]);

  issues.reset();
  await page.goto("/admin/users");
  await expectCleanPage(page, issues, "/admin/users with the expiry notice", {
    h1: "Users",
  });
  await expect(
    page.getByRole("alert").filter({ hasText: title }),
  ).toBeVisible();
  await page.emulateMedia({ colorScheme: "dark" });
  await expectNoSeriousA11yViolations(page);
  await page.emulateMedia({ colorScheme: "light" });

  // Reset through the confirmation: no password, the default is back and the notice is gone.
  issues.reset();
  await page.goto("/admin/settings?tab=mail");
  await page.getByRole("button", { name: "Reset to default" }).click();
  const confirm = page.getByRole("alertdialog", {
    name: "Reset mail to default?",
  });
  await confirm.getByRole("button", { name: "Reset mail to default" }).click();
  await expect(
    page.getByText("Mail is back to the default setup.").first(),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Reset to default" }),
  ).toHaveCount(0);
  await page.goto("/admin/users");
  await expect(
    page.getByRole("heading", { level: 1, name: "Users" }),
  ).toBeVisible();
  await expect(page.getByText(title)).toHaveCount(0);
  expect(issues.take(), "resetting the setup").toEqual([]);
});

test("a non-admin has no Mail tab, sends no settings request and the API refuses them", async ({
  page,
}) => {
  test.setTimeout(120_000);
  const api = await adminApi();
  try {
    await ensurePersonas(api);
  } finally {
    await api.dispose();
  }

  // Every settings request the page makes, except the public read that every signed-in person
  // makes for the announcement banner.
  const settingsCalls: string[] = [];
  page.on("request", (req) => {
    const path = new URL(req.url()).pathname;
    if (
      path.startsWith("/api/v1/identity/settings") &&
      path !== "/api/v1/identity/settings/public"
    )
      settingsCalls.push(`${req.method()} ${path}`);
  });
  const issues = new IssueCollector(page);
  await signInAs(page, LEDGER_EDITOR);
  issues.reset();
  await page.goto("/admin/settings?tab=mail");
  await expect(
    page.getByText("Not available at your access level"),
  ).toBeVisible();
  await page.waitForLoadState("networkidle").catch(() => undefined);
  await expectNoSeriousA11yViolations(page);
  expect(settingsCalls, "settings requests of a non-admin").toEqual([]);
  expect(issues.take(), "console, page or API errors").toEqual([]);

  // The refusal at the API, for all three mail routes (a ROOT permission: 403, never 404).
  const ctx = await request.newContext({
    baseURL: GATEWAY_URL,
    ignoreHTTPSErrors: true,
  });
  try {
    const login = await ctx.post("/api/v1/identity/auth/login", {
      data: {
        username: LEDGER_EDITOR.username,
        password: LEDGER_EDITOR.password,
      },
    });
    const { access_token } = (await login.json()) as { access_token: string };
    const headers = { Authorization: `Bearer ${access_token}` };
    const withMatch = { ...headers, "If-Match": '"mail-r0"' };
    const put = await ctx.put("/api/v1/identity/settings/mail", {
      headers: withMatch,
      data: {
        values: {
          provider: "smtp",
          smtp: {
            host: MAIL_E2E.host,
            port: MAIL_E2E.port,
            tls: "starttls",
            username: MAIL_E2E.username,
          },
        },
        secrets: { smtp_password: "not-the-real-one" },
        current_password: LEDGER_EDITOR.password,
      },
    });
    expect(put.status()).toBe(403);
    const del = await ctx.delete("/api/v1/identity/settings/mail", {
      headers: withMatch,
    });
    expect(del.status()).toBe(403);
    const test_ = await ctx.post("/api/v1/identity/settings/mail/test", {
      headers,
      data: {},
    });
    expect(test_.status()).toBe(403);
  } finally {
    await ctx.dispose();
  }
});

test("an Entra Global admin finds the tab locked and Edit mail setup starts the Microsoft sign-in again", async ({
  page,
}) => {
  test.setTimeout(180_000);
  const issues = new IssueCollector(page);

  // Alice signs in through the mock first: her first request creates the user record a grant needs.
  await page.goto("/signin");
  await page.getByRole("button", { name: "Sign in with Microsoft" }).click();
  await expect(
    page.getByRole("heading", { level: 1, name: "Welcome, Alice" }),
  ).toBeVisible({ timeout: 30_000 });

  const api = await adminApi();
  const principalId = `entra:${GRAPH_TENANT}:${ALICE_OID}`;
  const root = await rootId(api);
  try {
    await revokeGlobalAdmin(api, principalId); // a grant left by an aborted run
    await api.post(`identity/folders/${root}/grants`, {
      principal_type: "user",
      principal_id: principalId,
      role: "global_admin",
    });

    // Locked: the active setup and a "Change mail setup" card, no form, no disabled controls.
    issues.reset();
    await page.goto("/admin/settings?tab=mail");
    await expect(
      page.getByText("Change mail setup", { exact: true }),
    ).toBeVisible();
    await expect(
      page.getByText(
        "You sign in with Microsoft. Microsoft asks you to sign in again before you can change mail settings.",
      ),
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Save mail settings" }),
    ).toHaveCount(0);
    await expect(page.getByLabel("Your password", { exact: true })).toHaveCount(
      0,
    );
    await expectNoSeriousA11yViolations(page);
    expect(issues.take(), "the locked tab").toEqual([]);

    // Edit mail setup goes to Microsoft with prompt=login, max_age=0 and the single-use nonce. The
    // mock honours the prompt: it shows its sign-in form instead of signing straight in.
    await page.getByRole("button", { name: "Edit mail setup" }).click();
    await expect(
      page.getByRole("heading", { name: "Mock OAuth2 Server Sign-in" }),
    ).toBeVisible({ timeout: 30_000 });
    const asked = new URL(page.url());
    expect(asked.pathname).toMatch(/\/entra\/authorize$/);
    expect(asked.searchParams.get("prompt")).toBe("login");
    expect(asked.searchParams.get("max_age")).toBe("0");
    expect((asked.searchParams.get("nonce") ?? "").length).toBeGreaterThan(8);

    // Signing in again returns to the tab. Identity may answer 403 for the ID token (see above).
    issues.reset([403]);
    await page.locator("input[name=username]").fill("alice");
    await page.getByRole("button", { name: "Sign-in", exact: true }).click();
    await page.waitForURL(/\/admin\/settings\?tab=mail/, { timeout: 30_000 });
    const unlocked = page.getByText("You confirmed it's you.");
    const notCompleted = page.getByText("Sign-in again was not completed.");
    await expect(unlocked.or(notCompleted)).toBeVisible({ timeout: 30_000 });
    const path = (await unlocked.isVisible())
      ? "unlocked"
      : "return-failed (the mock's ID token carries scp)";
    test.info().annotations.push({ type: "step-up path", description: path });
    console.log(`Entra step-up in the browser: ${path}`);
    if (await unlocked.isVisible()) {
      await expect(
        page.getByRole("button", { name: "Save mail settings" }),
      ).toBeVisible();
    } else {
      await expect(
        page.getByRole("button", { name: "Edit mail setup" }),
      ).toBeVisible();
      await expect(
        page.getByRole("button", { name: "Save mail settings" }),
      ).toHaveCount(0);
    }
    await expectNoSeriousA11yViolations(page);
    // Nothing was typed or saved: the only API refusal allowed is the re-authentication's own.
    expect(
      issues
        .take()
        .filter(
          (issue) => !/\/settings\/mail\/step-up answered 403/.test(issue),
        ),
      "console, page or API errors after the return",
    ).toEqual([]);
  } finally {
    try {
      await revokeGlobalAdmin(api, principalId);
      const left = await listAll<Grant>(api, `identity/folders/${root}/grants`);
      expect(
        left.some(
          (g) => g.principal_id === principalId && g.role === "global_admin",
        ),
        "Alice's temporary Global admin grant is gone",
      ).toBe(false);
    } finally {
      await api.dispose();
    }
  }
});
