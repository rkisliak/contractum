// The Mail tab for an Entra admin: locked until a fresh Microsoft sign-in, the redirect that
// starts it, the unlocked form that sends the one-time grant instead of a password, and every way
// the grant can fail. The grant lives in memory only. The API and MSAL are stubbed.
import { mailCopy } from "./mailCopy";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { MailState, SettingsOut, SettingsSection } from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import { http, HttpResponse } from "@/test/msw";
import { makeMe, renderApp, testConfig } from "@/test/renderApp";
import {
  admin,
  folders,
  LOAD,
  problem,
  settingsBody,
  settingsSequence,
  SETTINGS,
} from "@/test/settings-fixtures";
import {
  clearMailStepUpGrant,
  MAIL_STEP_UP_PENDING_KEY,
  mailStepUpState,
  resetMailStepUpForTests,
  setMailStepUpFailure,
  setMailStepUpGrant,
} from "./mailStepUp";

const msal = vi.hoisted(() => ({ startEntraStepUp: vi.fn() }));
vi.mock("@/auth/msal", async (original) => ({
  ...(await original<typeof import("@/auth/msal")>()),
  startEntraStepUp: msal.startEntraStepUp,
}));

const entraAdmin = makeMe({ ...admin, idp: "entra" });
const MAIL_URL = "*/api/v1/identity/settings/mail";
const START_URL = "*/api/v1/identity/settings/mail/step-up/start";
const GRANT = "grant-canary-5c0e";
const SECRET = "typed-secret-canary-2b9d";
const SMTP_VALUES = {
  provider: "smtp",
  smtp: {
    host: "smtp.example.test",
    port: 587,
    tls: "starttls",
    username: "mailer",
  },
  graph: null,
};
const GRAPH_VALUES = {
  provider: "graph",
  smtp: null,
  graph: {
    tenant_id: "11111111-2222-4333-8444-555555555555",
    client_id: "7c1e5d2a-4b8f-4a36-9e0d-3f2a6b1c8d54",
    mailbox: "noreply@example.test",
    secret_expires_at: "2027-01-10",
  },
};

function mailState(over: Partial<MailState> = {}): MailState {
  return {
    active_method: "smtp",
    active_server: {
      kind: "smtp",
      host: "smtp.example.test",
      port: 587,
      tls: "starttls",
      mailbox: null,
    },
    helm_smtp: null,
    last_send: null,
    last_test: null,
    mail_service_reachable: true,
    mailpit_evaluation: false,
    managed_by_helm: false,
    secret_expiry: null,
    secrets: { smtp_password: "set", graph_client_secret: "not-set" },
    source: "admin",
    ...over,
  };
}

function section(
  values: Record<string, unknown>,
  mail: MailState,
  revision = 3,
): SettingsSection {
  return {
    section: "mail",
    values,
    defaults: {},
    defaults_source: "built-in",
    revision,
    etag: `"mail-r${String(revision)}"`,
    updated_at: null,
    updated_by: null,
    mail,
  };
}

const body = (s: SettingsSection): SettingsOut => ({
  ...settingsBody(),
  sections: [s],
});

function open(
  values: Record<string, unknown>,
  mail: MailState,
  handlers: NonNullable<
    NonNullable<Parameters<typeof renderApp>[1]>["handlers"]
  > = [],
) {
  return renderApp("/admin/settings?tab=mail", {
    me: entraAdmin,
    folders,
    config: { entraEnabled: true },
    handlers: [
      ...handlers,
      http.get(SETTINGS, () => HttpResponse.json(body(section(values, mail)))),
    ],
  });
}

const future = () => Date.now() + 600_000;

function storageText(storage: Storage): string {
  const parts: string[] = [];
  for (let index = 0; index < storage.length; index += 1) {
    const key = storage.key(index);
    if (key !== null) parts.push(key, storage.getItem(key) ?? "");
  }
  return parts.join("\n");
}

beforeEach(() => {
  msal.startEntraStepUp.mockReset();
  msal.startEntraStepUp.mockResolvedValue(undefined);
});

afterEach(() => {
  tokenStore.clear();
  resetMailStepUpForTests();
  window.sessionStorage.clear();
});

describe("the Mail tab for an Entra admin, locked", () => {
  it("shows the setup with an Edit mail setup button and no form, password card or Save", async () => {
    open(SMTP_VALUES, mailState());
    expect(
      await screen.findByRole("heading", { name: "Change mail setup" }, LOAD),
    ).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Edit mail setup" }),
    ).toBeVisible();
    expect(
      screen.getByText(
        /Microsoft asks you to sign in again before you can change mail settings\./,
      ),
    ).toBeVisible();
    expect(screen.queryByLabelText("Host")).toBeNull();
    expect(
      screen.queryByRole("button", { name: "Save mail settings" }),
    ).toBeNull();
    expect(screen.queryByText("Confirm it's you")).toBeNull();
    expect(screen.queryByLabelText("Your password")).toBeNull();
    // Test and reset need no re-authentication.
    expect(
      screen.getByRole("button", { name: "Send test email" }),
    ).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Reset to default" }),
    ).toBeVisible();
  });

  it("asks identity for a nonce, marks the return and sends the browser to Microsoft", async () => {
    const actor = userEvent.setup();
    let posts = 0;
    open(SMTP_VALUES, mailState(), [
      http.post(START_URL, () => {
        posts += 1;
        return HttpResponse.json({
          nonce: "nonce-from-identity",
          expires_at: "2026-11-28T10:05:00Z",
        });
      }),
    ]);
    await actor.click(
      await screen.findByRole("button", { name: "Edit mail setup" }, LOAD),
    );
    await waitFor(() => {
      expect(msal.startEntraStepUp).toHaveBeenCalledTimes(1);
    });
    expect(posts).toBe(1);
    expect(msal.startEntraStepUp).toHaveBeenCalledWith(
      expect.objectContaining({
        entraEnabled: true,
        apiBase: testConfig.apiBase,
      }),
      { nonce: "nonce-from-identity", redirect: "/admin/settings?tab=mail" },
    );
    // Only the fact that a re-authentication is pending is stored: a time, no nonce, no grant.
    const marker = window.sessionStorage.getItem(MAIL_STEP_UP_PENDING_KEY);
    expect(Number(marker)).toBeGreaterThan(0);
    expect(storageText(window.sessionStorage)).not.toContain(
      "nonce-from-identity",
    );
    // The page is leaving: the button stays busy.
    const busy = screen.getByRole("button", {
      name: "Opening Microsoft sign-in…",
    });
    expect(busy).toHaveAttribute("aria-busy", "true");
  });

  it("explains that re-authentication is unavailable and hides the button that cannot work", async () => {
    const actor = userEvent.setup();
    open(SMTP_VALUES, mailState(), [
      http.post(START_URL, () => problem(403, "step-up-unavailable")),
    ]);
    await actor.click(
      await screen.findByRole("button", { name: "Edit mail setup" }, LOAD),
    );
    expect(
      await screen.findByText("Re-authentication is not available."),
    ).toBeVisible();
    expect(
      screen.getByText(/A Global admin with a local account can change them\./),
    ).toBeVisible();
    expect(msal.startEntraStepUp).not.toHaveBeenCalled();
    expect(window.sessionStorage.getItem(MAIL_STEP_UP_PENDING_KEY)).toBeNull();
    expect(
      screen.queryByRole("button", { name: "Edit mail setup" }),
    ).toBeNull();
    expect(screen.queryByLabelText("Host")).toBeNull();
    expect(
      screen.getByRole("button", { name: "Reset to default" }),
    ).toBeVisible();
  });

  it("shows another start problem as an alert and lets the admin try again", async () => {
    const actor = userEvent.setup();
    open(SMTP_VALUES, mailState(), [
      http.post(START_URL, () => problem(503, "service-unavailable")),
    ]);
    await actor.click(
      await screen.findByRole("button", { name: "Edit mail setup" }, LOAD),
    );
    expect(
      (await screen.findAllByText(/unavailable|try again/i)).length,
    ).toBeGreaterThan(0);
    expect(msal.startEntraStepUp).not.toHaveBeenCalled();
    expect(
      screen.getByRole("button", { name: "Edit mail setup" }),
    ).not.toHaveAttribute("aria-busy", "true");
  });

  it("clears the marker and shows an alert when the redirect cannot start", async () => {
    const actor = userEvent.setup();
    msal.startEntraStepUp.mockRejectedValue(
      new Error("interaction_in_progress"),
    );
    open(SMTP_VALUES, mailState(), [
      http.post(START_URL, () =>
        HttpResponse.json({
          nonce: "n-1",
          expires_at: "2026-11-28T10:05:00Z",
        }),
      ),
    ]);
    await actor.click(
      await screen.findByRole("button", { name: "Edit mail setup" }, LOAD),
    );
    await waitFor(() => {
      expect(screen.getAllByRole("alert").length).toBeGreaterThan(0);
    });
    expect(window.sessionStorage.getItem(MAIL_STEP_UP_PENDING_KEY)).toBeNull();
    expect(
      screen.getByRole("button", { name: "Edit mail setup" }),
    ).not.toHaveAttribute("aria-busy", "true");
  });

  it("says the sign-in was not completed after a failed return, once, with the button to try again", async () => {
    setMailStepUpFailure("return-failed");
    open(SMTP_VALUES, mailState());
    expect(
      await screen.findByText("Sign-in again was not completed.", {}, LOAD),
    ).toBeVisible();
    expect(screen.getByText("Nothing was changed. Try again.")).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Edit mail setup" }),
    ).toBeVisible();
    // The module forgets it: another visit to the tab does not repeat the warning.
    await waitFor(() => {
      expect(mailStepUpState().failure).toBeNull();
    });
  });

  it("keeps the form locked and drops the button after a return that cannot work", async () => {
    setMailStepUpFailure("unavailable");
    open(SMTP_VALUES, mailState());
    expect(
      await screen.findByText("Re-authentication is not available.", {}, LOAD),
    ).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Edit mail setup" }),
    ).toBeNull();
  });

  it("keeps Reset available while locked and sends it without a grant", async () => {
    const actor = userEvent.setup();
    let sent: Headers | null = null;
    const list = settingsSequence([
      body(section(SMTP_VALUES, mailState(), 3)),
      body(section({}, mailState({ source: "default" }), 4)),
    ]);
    renderApp("/admin/settings?tab=mail", {
      me: entraAdmin,
      folders,
      config: { entraEnabled: true },
      handlers: [
        list.handler,
        http.delete(MAIL_URL, ({ request }) => {
          sent = request.headers;
          return HttpResponse.json(
            section({}, mailState({ source: "default" }), 4),
          );
        }),
      ],
    });
    await actor.click(
      await screen.findByRole("button", { name: "Reset to default" }, LOAD),
    );
    const dialog = await screen.findByRole("alertdialog");
    await actor.click(
      within(dialog).getByRole("button", { name: "Reset mail to default" }),
    );
    expect(
      await screen.findByText("Mail is back to the default setup."),
    ).toBeVisible();
    expect(sent).not.toBeNull();
  });

  it("locks again when the session ends", () => {
    tokenStore.set("session-token", 900);
    setMailStepUpGrant(GRANT, future());
    expect(mailStepUpState().held).toBe(true);
    tokenStore.clear();
    expect(mailStepUpState().held).toBe(false);
  });
});

describe("the Mail tab for an Entra admin, unlocked", () => {
  const moved = {
    ...SMTP_VALUES,
    smtp: { ...SMTP_VALUES.smtp, host: "smtp2.example.test" },
  };

  async function changeHost(actor: ReturnType<typeof userEvent.setup>) {
    const host = await screen.findByLabelText("Host", {}, LOAD);
    await actor.clear(host);
    await actor.type(host, "smtp2.example.test");
    await actor.type(screen.getByLabelText("Password"), SECRET);
    await actor.click(
      screen.getByRole("button", { name: "Save mail settings" }),
    );
  }

  it("shows You confirmed it's you and the form with no password card", async () => {
    setMailStepUpGrant(GRANT, future());
    open(SMTP_VALUES, mailState());
    expect(
      await screen.findByText("You confirmed it's you.", {}, LOAD),
    ).toBeVisible();
    expect(screen.getByLabelText("Host")).toBeEnabled();
    expect(
      screen.getByRole("button", { name: "Save mail settings" }),
    ).toBeVisible();
    expect(screen.queryByLabelText("Your password")).toBeNull();
    expect(
      screen.queryByRole("heading", { name: "Confirm it's you" }),
    ).toBeNull();
    expect(
      screen.queryByRole("button", { name: "Edit mail setup" }),
    ).toBeNull();
    expect(
      screen.queryByRole("heading", { name: "Change mail setup" }),
    ).toBeNull();
  });

  it("sends the grant and no password with the save, then locks again with the result shown", async () => {
    const actor = userEvent.setup();
    setMailStepUpGrant(GRANT, future());
    const seen: { body: Record<string, unknown>; etag: string | null }[] = [];
    const list = settingsSequence([
      body(section(SMTP_VALUES, mailState(), 3)),
      body(section(moved, mailState(), 4)),
    ]);
    const { queryClient } = renderApp("/admin/settings?tab=mail", {
      me: entraAdmin,
      folders,
      config: { entraEnabled: true },
      handlers: [
        list.handler,
        http.put(MAIL_URL, async ({ request }) => {
          seen.push({
            body: (await request.json()) as Record<string, unknown>,
            etag: request.headers.get("if-match"),
          });
          return HttpResponse.json(section(moved, mailState(), 4));
        }),
      ],
    });
    await changeHost(actor);
    expect(await screen.findByText("Mail settings saved.")).toBeVisible();
    expect(seen).toHaveLength(1);
    expect(seen[0]?.etag).toBe('"mail-r3"');
    expect(seen[0]?.body).toMatchObject({
      step_up_grant: GRANT,
      secrets: { smtp_password: SECRET },
    });
    expect(seen[0]?.body).not.toHaveProperty("current_password");
    // The grant is spent: the tab is locked again.
    await waitFor(() => {
      expect(
        screen.getByRole("button", { name: "Edit mail setup" }),
      ).toBeVisible();
    });
    expect(screen.queryByLabelText("Host")).toBeNull();
    expect(mailStepUpState().held).toBe(false);
    // Neither the grant nor the secret is left anywhere.
    await waitFor(() => {
      const variables = JSON.stringify(
        queryClient
          .getMutationCache()
          .getAll()
          .map((mutation) => mutation.state.variables),
      );
      expect(variables).not.toContain(GRANT);
      expect(variables).not.toContain(SECRET);
    });
    const queries = JSON.stringify(
      queryClient
        .getQueryCache()
        .getAll()
        .map((query) => query.state.data),
    );
    for (const text of [GRANT, SECRET]) {
      expect(document.body.innerHTML).not.toContain(text);
      expect(queries).not.toContain(text);
      expect(window.location.href).not.toContain(text);
      expect(storageText(window.localStorage)).not.toContain(text);
      expect(storageText(window.sessionStorage)).not.toContain(text);
    }
  });

  it.each(["step-up-required", "step-up-invalid"])(
    "shows Sign in again to save inline for a %s refusal, never as a session expiry",
    async (slug) => {
      const actor = userEvent.setup();
      tokenStore.set("session-token", 900);
      setMailStepUpGrant(GRANT, future());
      open(SMTP_VALUES, mailState(), [
        http.put(MAIL_URL, () => problem(403, slug)),
      ]);
      await changeHost(actor);
      expect(await screen.findByText("Sign in again to save.")).toBeVisible();
      expect(
        screen.getByText(
          "Microsoft needs to confirm it's you again. Typed secrets are not kept when you sign in again.",
        ),
      ).toBeVisible();
      expect(
        screen.getByRole("button", { name: "Edit mail setup" }),
      ).toBeVisible();
      // Locked, with nothing typed left, and the session untouched.
      expect(screen.queryByLabelText("Host")).toBeNull();
      expect(document.body.innerHTML).not.toContain(SECRET);
      expect(mailStepUpState().held).toBe(false);
      expect(window.location.pathname).not.toBe("/signin");
      expect(tokenStore.get()?.token).toBe("session-token");
    },
  );

  it("keeps the form unlocked for a 403 that is not about the sign-in", async () => {
    const actor = userEvent.setup();
    setMailStepUpGrant(GRANT, future());
    open(SMTP_VALUES, mailState(), [
      http.put(MAIL_URL, () => problem(403, "forbidden")),
    ]);
    await changeHost(actor);
    expect(await screen.findByText("forbidden")).toBeInTheDocument();
    expect(screen.queryByText("Sign in again to save.")).toBeNull();
    expect(screen.getByLabelText("Host")).toBeVisible();
  });

  it("keeps the form unlocked after a failure that is no refusal", async () => {
    const actor = userEvent.setup();
    setMailStepUpGrant(GRANT, future());
    open(SMTP_VALUES, mailState(), [
      http.put(MAIL_URL, () => problem(500, "internal-error")),
    ]);
    await changeHost(actor);
    expect(await screen.findByText("internal-error")).toBeInTheDocument();
    expect(screen.queryByText("Sign in again to save.")).toBeNull();
    expect(screen.getByLabelText("Host")).toBeVisible();
  });

  it("maps step-up-unavailable on a save to the unavailable message", async () => {
    const actor = userEvent.setup();
    setMailStepUpGrant(GRANT, future());
    open(SMTP_VALUES, mailState(), [
      http.put(MAIL_URL, () => problem(403, "step-up-unavailable")),
    ]);
    await changeHost(actor);
    expect(
      await screen.findByText("Re-authentication is not available."),
    ).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Edit mail setup" }),
    ).toBeNull();
  });

  it("sends no request with an expired grant and asks for a new sign-in", async () => {
    const actor = userEvent.setup();
    setMailStepUpGrant(GRANT, Date.now() - 1000);
    let puts = 0;
    open(SMTP_VALUES, mailState(), [
      http.put(MAIL_URL, () => {
        puts += 1;
        return HttpResponse.json(section(moved, mailState(), 4));
      }),
    ]);
    await changeHost(actor);
    expect(await screen.findByText("Sign in again to save.")).toBeVisible();
    expect(puts).toBe(0);
    expect(document.body.innerHTML).not.toContain(SECRET);
  });

  it("needs no grant for an expiry-only change and sends none", async () => {
    const actor = userEvent.setup();
    setMailStepUpGrant(GRANT, future());
    const bodies: Record<string, unknown>[] = [];
    open(
      GRAPH_VALUES,
      mailState({
        active_method: "graph",
        active_server: {
          kind: "graph",
          host: null,
          port: null,
          tls: null,
          mailbox: "noreply@example.test",
        },
        secrets: { smtp_password: "not-set", graph_client_secret: "set" },
      }),
      [
        http.put(MAIL_URL, async ({ request }) => {
          bodies.push((await request.json()) as Record<string, unknown>);
          return HttpResponse.json(
            section(GRAPH_VALUES, mailState({ active_method: "graph" }), 4),
          );
        }),
      ],
    );
    const expiry = await screen.findByLabelText(
      /Client secret expiry/,
      {},
      LOAD,
    );
    await actor.clear(expiry);
    await actor.type(expiry, "2027-06-30");
    await actor.click(
      screen.getByRole("button", { name: "Save mail settings" }),
    );
    expect(await screen.findByText("Mail settings saved.")).toBeVisible();
    expect(bodies).toHaveLength(1);
    expect(bodies[0]).not.toHaveProperty("step_up_grant");
    expect(bodies[0]).not.toHaveProperty("current_password");
  });

  it("stops at the field errors before spending the grant", async () => {
    const actor = userEvent.setup();
    setMailStepUpGrant(GRANT, future());
    let puts = 0;
    open(SMTP_VALUES, mailState(), [
      http.put(MAIL_URL, () => {
        puts += 1;
        return HttpResponse.json(section(moved, mailState(), 4));
      }),
    ]);
    const host = await screen.findByLabelText("Host", {}, LOAD);
    await actor.clear(host);
    await actor.type(host, "smtp2.example.test");
    await actor.click(
      screen.getByRole("button", { name: "Save mail settings" }),
    );
    expect(
      await screen.findByText("Enter a value or keep the current one."),
    ).toBeVisible();
    expect(puts).toBe(0);
    expect(mailStepUpState().held).toBe(true);
    clearMailStepUpGrant();
  });
});

describe("the Mail tab for a local admin", () => {
  it("never shows Edit mail setup or the Microsoft messages", async () => {
    renderApp("/admin/settings?tab=mail", {
      me: admin,
      folders,
      handlers: [
        http.get(SETTINGS, () =>
          HttpResponse.json(body(section(SMTP_VALUES, mailState()))),
        ),
      ],
    });
    expect(
      await screen.findByRole("button", { name: "Save mail settings" }, LOAD),
    ).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Edit mail setup" }),
    ).toBeNull();
    expect(screen.queryByText("You confirmed it's you.")).toBeNull();
    expect(screen.getByLabelText("Your password")).toBeVisible();
  });
});

describe("the expiry notice for a locked Entra admin", () => {
  it("offers no replace link, as the secret field is not shown", async () => {
    open(
      GRAPH_VALUES,
      mailState({
        active_method: "graph",
        active_server: {
          kind: "graph",
          host: null,
          port: null,
          tls: null,
          mailbox: "noreply@example.test",
        },
        secret_expiry: {
          days_left: 7,
          expires_on: "2027-01-10",
          level: "danger",
        },
      }),
    );
    expect(
      await screen.findByText("Entra client secret expires in 7 days"),
    ).toBeVisible();
    expect(
      screen.queryByRole("link", { name: mailCopy.expiry.replaceLink }),
    ).toBeNull();
  });
});
