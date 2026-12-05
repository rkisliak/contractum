// Settings > Mail (Phase 17): every mode of the tab, both methods, the presets, the save with the
// admin's password, every refusal, the reset and the guarantee that a typed secret never lingers
// in the DOM, the query cache or the mutation cache. The API is stubbed with msw.
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";
import type { MailState, SettingsOut, SettingsSection } from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import { http, HttpResponse } from "@/test/msw";
import { mailCopy } from "./mailCopy";
import { makeMe, renderApp } from "@/test/renderApp";
import {
  admin,
  folders,
  LOAD,
  problem,
  settingsBody,
  settingsSequence,
  SETTINGS,
} from "@/test/settings-fixtures";

afterEach(() => {
  tokenStore.clear();
  window.sessionStorage.clear();
});

const MAIL_URL = "*/api/v1/identity/settings/mail";
const TENANT = "11111111-2222-4333-8444-555555555555";
const CLIENT = "7c1e5d2a-4b8f-4a36-9e0d-3f2a6b1c8d54";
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
    tenant_id: TENANT,
    client_id: CLIENT,
    mailbox: "noreply@example.test",
    secret_expires_at: "2027-01-10",
  },
};

function mailState(over: Partial<MailState> = {}): MailState {
  return {
    active_method: "smtp",
    active_server: null,
    helm_smtp: null,
    last_send: null,
    last_test: null,
    mail_service_reachable: true,
    mailpit_evaluation: false,
    managed_by_helm: false,
    secret_expiry: null,
    secrets: { smtp_password: "not-set", graph_client_secret: "not-set" },
    source: "default",
    ...over,
  };
}

const adminSmtp = () =>
  mailState({
    source: "admin",
    active_server: {
      kind: "smtp",
      host: "smtp.example.test",
      port: 587,
      tls: "starttls",
      mailbox: null,
    },
    secrets: { smtp_password: "set", graph_client_secret: "not-set" },
  });

const adminGraph = (expiry: MailState["secret_expiry"] = null) =>
  mailState({
    source: "admin",
    active_method: "graph",
    active_server: {
      kind: "graph",
      host: null,
      port: null,
      tls: null,
      mailbox: "noreply@example.test",
    },
    secrets: { smtp_password: "not-set", graph_client_secret: "set" },
    secret_expiry: expiry,
  });

function mailSection(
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

function body(section: SettingsSection): SettingsOut {
  return { ...settingsBody(), sections: [section] };
}

function open(
  values: Record<string, unknown>,
  mail: MailState,
  handlers: NonNullable<
    NonNullable<Parameters<typeof renderApp>[1]>["handlers"]
  > = [],
  me = admin,
) {
  return renderApp("/admin/settings?tab=mail", {
    me,
    folders,
    handlers: [
      ...handlers,
      http.get(SETTINGS, () =>
        HttpResponse.json(body(mailSection(values, mail))),
      ),
    ],
  });
}

/** Every key and value of a Web Storage area as one string. */
function storageText(storage: Storage): string {
  const parts: string[] = [];
  for (let index = 0; index < storage.length; index += 1) {
    const key = storage.key(index);
    if (key !== null) parts.push(key, storage.getItem(key) ?? "");
  }
  return parts.join("\n");
}

const SECRET = "typed-secret-canary-7f3a";
const PASSWORD = "admin-password-canary-91bc";

/** Moves the stored SMTP setup to another host and fills the secret and the admin's password. */
async function changeHostAndConfirm(
  actor: ReturnType<typeof userEvent.setup>,
  { password = PASSWORD }: { password?: string } = {},
) {
  const host = await screen.findByLabelText("Host", {}, LOAD);
  await actor.clear(host);
  await actor.type(host, "smtp2.example.test");
  await actor.type(screen.getByLabelText("Password"), SECRET);
  if (password !== "") {
    await actor.type(screen.getByLabelText("Your password"), password);
  }
  await actor.click(screen.getByRole("button", { name: "Save mail settings" }));
}

describe("the Mail tab", () => {
  it("shows the Default source and Never badges when nothing is stored", async () => {
    open({}, mailState());
    const card = (
      await screen.findByRole("heading", { name: "Active setup" }, LOAD)
    ).parentElement as HTMLElement;
    expect(
      within(card).getByText(
        "Mail uses the default setup from your Helm values. Choose a delivery method below to use your own.",
      ),
    ).toBeVisible();
    expect(within(card).getByText("Default")).toBeVisible();
    expect(within(card).getAllByText("Never")).toHaveLength(2);
    expect(
      screen.queryByRole("button", { name: "Reset to default" }),
    ).toBeNull();
  });

  it("shows a stored SMTP setup with its server, encryption and last results", async () => {
    open(SMTP_VALUES, {
      ...adminSmtp(),
      last_test: { outcome: "accepted", at: "2026-11-27T10:00:00Z" },
      last_send: {
        outcome: "credentials-rejected",
        at: "2026-11-27T11:00:00Z",
      },
    });
    const card = (
      await screen.findByRole("heading", { name: "Active setup" }, LOAD)
    ).parentElement as HTMLElement;
    expect(within(card).getByText("Admin")).toBeVisible();
    expect(within(card).getByText("smtp.example.test:587")).toBeVisible();
    expect(within(card).getByText(/STARTTLS/)).toBeVisible();
    expect(within(card).getByText("Accepted by server")).toBeVisible();
    expect(within(card).getByText("Sign-in rejected")).toBeVisible();
    expect(within(card).queryByText("Client secret expires")).toBeNull();
    expect(
      screen.getByRole("button", { name: "Reset to default" }),
    ).toBeVisible();
  });

  it("shows a stored Graph setup with the mailbox and the recorded expiry", async () => {
    open(
      GRAPH_VALUES,
      adminGraph({ days_left: 90, expires_on: "2027-01-10", level: "none" }),
    );
    const card = (
      await screen.findByRole("heading", { name: "Active setup" }, LOAD)
    ).parentElement as HTMLElement;
    expect(within(card).getByText("Microsoft Graph")).toBeVisible();
    expect(within(card).getByText("noreply@example.test")).toBeVisible();
    expect(within(card).getByText(/90 days left/)).toBeVisible();
    expect(screen.getByLabelText("Tenant ID")).toHaveValue(TENANT);
    expect(screen.getByText("Restrict Graph to this mailbox")).toBeVisible();
    expect(
      screen.getByRole("link", {
        name: /Restrict Graph Mail.Send to one mailbox/,
      }),
    ).toHaveAttribute("target", "_blank");
  });

  it("shows no expiry date and the helper when a Graph setup records none", async () => {
    open(
      {
        ...GRAPH_VALUES,
        graph: { ...GRAPH_VALUES.graph, secret_expires_at: null },
      },
      adminGraph(null),
    );
    const card = (
      await screen.findByRole("heading", { name: "Active setup" }, LOAD)
    ).parentElement as HTMLElement;
    expect(within(card).getByText("Not recorded")).toBeVisible();
    expect(
      screen.getByText(
        /No expiry date is recorded, so no warning will appear\./,
      ),
    ).toBeVisible();
  });

  it("shows only a view-only card under Helm management", async () => {
    open(
      {},
      mailState({
        source: "helm",
        managed_by_helm: true,
        helm_smtp: {
          host: "smtp.helm.test",
          port: 465,
          tls: "implicit",
          username: "helm-user",
          password_set: true,
        },
      }),
    );
    expect(
      await screen.findByRole(
        "heading",
        { name: "Managed in Helm (view only)" },
        LOAD,
      ),
    ).toBeVisible();
    expect(screen.getByText("Helm manages mail.")).toBeVisible();
    expect(screen.getByText("smtp.helm.test")).toBeVisible();
    expect(screen.getByText("Implicit TLS")).toBeVisible();
    expect(screen.getByText("Set")).toBeVisible();
    expect(screen.queryByLabelText("Host")).toBeNull();
    expect(
      screen.queryByRole("button", { name: "Save mail settings" }),
    ).toBeNull();
    expect(
      screen.queryByRole("button", { name: "Reset to default" }),
    ).toBeNull();
  });

  it("warns under Mailpit evaluation and keeps the form editable", async () => {
    open(
      {},
      mailState({
        active_method: "mailpit",
        mailpit_evaluation: true,
        active_server: {
          kind: "smtp",
          host: "mailpit",
          port: 1025,
          tls: "starttls",
          mailbox: null,
        },
      }),
    );
    expect(
      await screen.findByText("Mailpit evaluation is on.", {}, LOAD),
    ).toBeVisible();
    expect(
      screen.getByRole("link", {
        name: /Switch from Mailpit to your mail server/,
      }),
    ).toHaveAttribute(
      "href",
      "https://rkisliak.github.io/contractum/admin/outgoing-mail/#switch-from-mailpit-to-your-mail-server",
    );
    expect(screen.getByText("Mailpit (evaluation)")).toBeVisible();
    expect(screen.getByLabelText("Host")).toBeEnabled();
    expect(
      screen.getByRole("button", { name: "Save mail settings" }),
    ).toBeVisible();
  });

  it("puts a notice about an unreadable stored secret above the setup", async () => {
    open(SMTP_VALUES, {
      ...adminSmtp(),
      secrets: { smtp_password: "unreadable", graph_client_secret: "not-set" },
    });
    expect(
      await screen.findByText("Stored secret cannot be read.", {}, LOAD),
    ).toBeVisible();
    expect(screen.getByText("Enter it again")).toBeVisible();
  });

  it("fills host, port and encryption from a preset and falls back to Custom server", async () => {
    const actor = userEvent.setup();
    open({}, mailState());
    const preset = await screen.findByLabelText("Provider preset", {}, LOAD);
    await actor.selectOptions(preset, "microsoft-365");
    expect(screen.getByLabelText("Host")).toHaveValue("smtp.office365.com");
    expect(screen.getByLabelText("Port")).toHaveValue("587");
    expect(screen.getByLabelText("Encryption")).toHaveValue("starttls");
    expect(
      screen.getByText(/Microsoft Graph is the recommended choice/),
    ).toBeVisible();
    await actor.type(screen.getByLabelText("Host"), "x");
    expect(screen.getByLabelText("Provider preset")).toHaveValue("custom");
    expect(
      screen.queryByText(/Microsoft Graph is the recommended choice/),
    ).toBeNull();
    await actor.selectOptions(
      screen.getByLabelText("Provider preset"),
      "gmail",
    );
    expect(screen.getByLabelText("Host")).toHaveValue("smtp.gmail.com");
    expect(
      screen.getByText(/app password instead of your account password/),
    ).toBeVisible();
  });

  it("asks for the secret and the password again when the host changes", async () => {
    const actor = userEvent.setup();
    let calls = 0;
    open(SMTP_VALUES, adminSmtp(), [
      http.put(MAIL_URL, () => {
        calls += 1;
        return HttpResponse.json(mailSection(SMTP_VALUES, adminSmtp()));
      }),
    ]);
    const host = await screen.findByLabelText("Host", {}, LOAD);
    expect(
      screen.getByText("Stored encrypted. It cannot be shown again."),
    ).toBeVisible();
    await actor.clear(host);
    await actor.type(host, "smtp2.example.test");
    expect(screen.getByText("Enter it again")).toBeVisible();
    await actor.click(
      screen.getByRole("button", { name: "Save mail settings" }),
    );
    expect(
      screen.getByText("Enter a value or keep the current one."),
    ).toBeVisible();
    expect(
      screen.getByText(
        "Enter your password to change the server, sign-in details or mailbox.",
      ),
    ).toBeVisible();
    expect(calls).toBe(0);
  });

  it("asks for the Graph secret again when the mailbox changes", async () => {
    const actor = userEvent.setup();
    open(GRAPH_VALUES, adminGraph());
    const mailbox = await screen.findByLabelText("Sender mailbox", {}, LOAD);
    await actor.clear(mailbox);
    await actor.type(mailbox, "other@example.test");
    expect(screen.getByText("Enter it again")).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Keep current client secret" }),
    ).toBeNull();
  });

  it("saves the values, the typed secret and the password in one request with If-Match", async () => {
    const actor = userEvent.setup();
    let seen: { etag: string | null; json: unknown } | null = null;
    const moved = {
      ...SMTP_VALUES,
      smtp: { ...SMTP_VALUES.smtp, host: "smtp2.example.test" },
    };
    const list = settingsSequence([
      body(mailSection(SMTP_VALUES, adminSmtp(), 3)),
      body(mailSection(moved, adminSmtp(), 4)),
    ]);
    renderApp("/admin/settings?tab=mail", {
      me: admin,
      folders,
      handlers: [
        list.handler,
        http.put(MAIL_URL, async ({ request }) => {
          seen = {
            etag: request.headers.get("if-match"),
            json: await request.json(),
          };
          return HttpResponse.json(mailSection(moved, adminSmtp(), 4));
        }),
      ],
    });
    await changeHostAndConfirm(actor);
    expect(await screen.findByText("Mail settings saved.")).toBeVisible();
    expect(seen).toEqual({
      etag: '"mail-r3"',
      json: {
        values: {
          provider: "smtp",
          smtp: {
            host: "smtp2.example.test",
            port: 587,
            tls: "starttls",
            username: "mailer",
          },
          graph: null,
        },
        secrets: { smtp_password: SECRET },
        current_password: PASSWORD,
      },
    });
    // The secret control is back to its stored state and the password field is empty.
    await waitFor(() => {
      expect(screen.getByText("Set")).toBeVisible();
    });
    expect(screen.getByLabelText("Your password")).toHaveValue("");
  });

  it("sends no password for a change that touches no bound field", async () => {
    let json: unknown = null;
    open(GRAPH_VALUES, adminGraph(), [
      http.put(MAIL_URL, async ({ request }) => {
        json = await request.json();
        return HttpResponse.json(mailSection(GRAPH_VALUES, adminGraph()));
      }),
    ]);
    const actor = userEvent.setup();
    const expiry = await screen.findByLabelText(
      /Client secret expiry/,
      {},
      LOAD,
    );
    fireEvent.change(expiry, { target: { value: "2027-02-01" } });
    await actor.click(
      screen.getByRole("button", { name: "Save mail settings" }),
    );
    expect(await screen.findByText("Mail settings saved.")).toBeVisible();
    expect(json).toEqual({
      values: {
        provider: "graph",
        smtp: null,
        graph: {
          tenant_id: TENANT,
          client_id: CLIENT,
          mailbox: "noreply@example.test",
          secret_expires_at: "2027-02-01",
        },
      },
      secrets: {},
    });
  });

  it("shows a wrong password inline, clears only the password and keeps the rest", async () => {
    const actor = userEvent.setup();
    open(SMTP_VALUES, adminSmtp(), [
      http.put(MAIL_URL, () => problem(403, "step-up-invalid")),
    ]);
    await changeHostAndConfirm(actor);
    expect(
      await screen.findByText("That password is not correct."),
    ).toBeVisible();
    expect(screen.getByLabelText("Your password")).toHaveValue("");
    expect(screen.getByLabelText("Host")).toHaveValue("smtp2.example.test");
    expect(screen.getByLabelText("Password")).toHaveValue(SECRET);
    // Still signed in: the page and the form are intact.
    expect(
      screen.getByRole("button", { name: "Save mail settings" }),
    ).toBeVisible();
  });

  it("asks for the password when the server says it is required", async () => {
    const actor = userEvent.setup();
    open(SMTP_VALUES, adminSmtp(), [
      http.put(MAIL_URL, () => problem(403, "step-up-required")),
    ]);
    await changeHostAndConfirm(actor);
    expect(
      await screen.findByText(
        "Enter your password to change the server, sign-in details or mailbox.",
      ),
    ).toBeVisible();
  });

  it("shows 'changed elsewhere' with a reload on a 412", async () => {
    const actor = userEvent.setup();
    open(SMTP_VALUES, adminSmtp(), [
      http.put(MAIL_URL, () => problem(412, "precondition-failed")),
    ]);
    await changeHostAndConfirm(actor);
    expect(
      await screen.findByText("These settings changed elsewhere"),
    ).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Reload settings" }),
    ).toBeVisible();
  });

  it("shows 'Helm now manages mail' on a 409", async () => {
    const actor = userEvent.setup();
    open(SMTP_VALUES, adminSmtp(), [
      http.put(MAIL_URL, () => problem(409, "settings-managed-by-helm")),
    ]);
    await changeHostAndConfirm(actor);
    expect(await screen.findByText("Helm now manages mail.")).toBeVisible();
  });

  it("shows the secret store warning on a 503", async () => {
    const actor = userEvent.setup();
    open(SMTP_VALUES, adminSmtp(), [
      http.put(MAIL_URL, () => problem(503, "secret-store-unavailable")),
    ]);
    await changeHostAndConfirm(actor);
    expect(
      await screen.findByText("Secrets cannot be stored right now."),
    ).toBeVisible();
  });

  it("shows the throttle wording on a 429 and keeps Save available", async () => {
    const actor = userEvent.setup();
    open(SMTP_VALUES, adminSmtp(), [
      http.put(MAIL_URL, () => problem(429, "too-many-attempts")),
    ]);
    await changeHostAndConfirm(actor);
    expect(
      await screen.findByText("Too many attempts, try again in a moment."),
    ).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Save mail settings" }),
    ).toBeEnabled();
  });

  it("puts a 422 host refusal on the field with the fixed message", async () => {
    const actor = userEvent.setup();
    open(SMTP_VALUES, adminSmtp(), [
      http.put(MAIL_URL, () =>
        problem(422, "validation-error", {
          errors: [
            {
              pointer: "/body/values/smtp/host",
              detail: "Resolves to 10.0.0.1",
            },
          ],
        }),
      ),
    ]);
    await changeHostAndConfirm(actor);
    expect(
      await screen.findByText(
        "This host could not be used. Check the name, or ask your platform operator whether it is allowed.",
      ),
    ).toBeVisible();
    expect(screen.queryByText(/10\.0\.0\.1/)).toBeNull();
  });

  it("puts a 422 pointer for the secret on the secret field", async () => {
    const actor = userEvent.setup();
    open(SMTP_VALUES, adminSmtp(), [
      http.put(MAIL_URL, () =>
        problem(422, "mail-secret-required", {
          errors: [
            {
              pointer: "/secrets/smtp_password",
              detail: "Enter the secret again.",
            },
          ],
        }),
      ),
    ]);
    await changeHostAndConfirm(actor);
    expect(await screen.findByText("Enter the secret again.")).toBeVisible();
  });

  it("shows the helper about a removed secret only when a stored one would go", async () => {
    const actor = userEvent.setup();
    open(GRAPH_VALUES, adminGraph());
    const smtp = await screen.findByRole("button", { name: "SMTP" }, LOAD);
    expect(
      screen.queryByText(
        "Saving one method removes the stored secret of the other.",
      ),
    ).toBeNull();
    await actor.click(smtp);
    expect(
      screen.getByText(
        "Saving one method removes the stored secret of the other.",
      ),
    ).toBeVisible();
    expect(screen.getByLabelText("Host")).toBeVisible();
  });

  it("does not show that helper on a fresh setup", async () => {
    const actor = userEvent.setup();
    open({}, mailState());
    await actor.click(
      await screen.findByRole("button", { name: "Microsoft Graph" }, LOAD),
    );
    expect(screen.getByLabelText("Tenant ID")).toBeVisible();
    expect(
      screen.queryByText(
        "Saving one method removes the stored secret of the other.",
      ),
    ).toBeNull();
  });

  it("discards the draft and the typed secret", async () => {
    const actor = userEvent.setup();
    open(SMTP_VALUES, adminSmtp());
    expect(await screen.findByLabelText("Host", {}, LOAD)).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Discard changes" }),
    ).toBeNull();
    await actor.type(screen.getByLabelText("Host"), "x");
    await actor.click(screen.getByRole("button", { name: "Discard changes" }));
    expect(screen.getByLabelText("Host")).toHaveValue("smtp.example.test");
    expect(
      screen.queryByRole("button", { name: "Discard changes" }),
    ).toBeNull();
  });

  it("orders the actions Save, Discard, then Reset to default last", async () => {
    const actor = userEvent.setup();
    open(SMTP_VALUES, adminSmtp());
    await actor.type(await screen.findByLabelText("Host", {}, LOAD), "x");
    const save = screen.getByRole("button", { name: "Save mail settings" });
    const discard = screen.getByRole("button", { name: "Discard changes" });
    const reset = screen.getByRole("button", { name: "Reset to default" });
    const follows = (a: Element, b: Element) =>
      (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0;
    expect(follows(save, discard)).toBe(true);
    expect(follows(discard, reset)).toBe(true);
  });

  it("resets after a confirmation that needs no password and focuses Keep my setup", async () => {
    const actor = userEvent.setup();
    let etag: string | null = null;
    const list = settingsSequence([
      body(mailSection(SMTP_VALUES, adminSmtp(), 3)),
      body(mailSection({}, mailState(), 4)),
    ]);
    renderApp("/admin/settings?tab=mail", {
      me: admin,
      folders,
      handlers: [
        list.handler,
        http.delete(MAIL_URL, ({ request }) => {
          etag = request.headers.get("if-match");
          return HttpResponse.json(mailSection({}, mailState(), 4));
        }),
      ],
    });
    await actor.click(
      await screen.findByRole("button", { name: "Reset to default" }, LOAD),
    );
    const dialog = await screen.findByRole("alertdialog", {
      name: "Reset mail to default?",
    });
    await waitFor(() => {
      expect(
        within(dialog).getByRole("button", { name: "Keep my setup" }),
      ).toHaveFocus();
    });
    expect(within(dialog).queryByLabelText(/password/i)).toBeNull();
    await actor.click(
      within(dialog).getByRole("button", { name: "Reset mail to default" }),
    );
    expect(
      await screen.findByText("Mail is back to the default setup."),
    ).toBeVisible();
    expect(etag).toBe('"mail-r3"');
    await waitFor(() => {
      expect(
        screen.queryByRole("button", { name: "Reset to default" }),
      ).toBeNull();
    });
    expect(screen.getByLabelText("Host")).toHaveValue("");
  });

  it("keeps the dialog open with the problem when the reset fails", async () => {
    const actor = userEvent.setup();
    open(SMTP_VALUES, adminSmtp(), [
      http.delete(MAIL_URL, () => problem(412, "precondition-failed")),
    ]);
    await actor.click(
      await screen.findByRole("button", { name: "Reset to default" }, LOAD),
    );
    const dialog = await screen.findByRole("alertdialog");
    await actor.click(
      within(dialog).getByRole("button", { name: "Reset mail to default" }),
    );
    expect(await within(dialog).findByRole("alert")).toBeVisible();
  });

  it("never keeps a typed secret or the password in the DOM, the query cache or the mutation cache", async () => {
    const actor = userEvent.setup();
    const moved = {
      ...SMTP_VALUES,
      smtp: { ...SMTP_VALUES.smtp, host: "smtp2.example.test" },
    };
    const list = settingsSequence([
      body(mailSection(SMTP_VALUES, adminSmtp(), 3)),
      body(mailSection(moved, adminSmtp(), 4)),
    ]);
    const { queryClient } = renderApp("/admin/settings?tab=mail", {
      me: admin,
      folders,
      handlers: [
        list.handler,
        http.put(MAIL_URL, () =>
          HttpResponse.json(mailSection(moved, adminSmtp(), 4)),
        ),
      ],
    });
    await changeHostAndConfirm(actor);
    expect(await screen.findByText("Mail settings saved.")).toBeVisible();
    await waitFor(() => {
      const variables = JSON.stringify(
        queryClient
          .getMutationCache()
          .getAll()
          .map((mutation) => mutation.state.variables),
      );
      expect(variables).not.toContain(SECRET);
      expect(variables).not.toContain(PASSWORD);
    });
    const queries = JSON.stringify(
      queryClient
        .getQueryCache()
        .getAll()
        .map((query) => query.state.data),
    );
    for (const text of [SECRET, PASSWORD]) {
      expect(document.body.innerHTML).not.toContain(text);
      expect(queries).not.toContain(text);
      expect(window.location.href).not.toContain(text);
      expect(storageText(window.localStorage)).not.toContain(text);
      expect(storageText(window.sessionStorage)).not.toContain(text);
    }
  });

  it("shows the setup read-only with no form and no Save for an Entra admin", async () => {
    open(SMTP_VALUES, adminSmtp(), [], makeMe({ ...admin, idp: "entra" }));
    expect(
      await screen.findByRole("heading", { name: "Active setup" }, LOAD),
    ).toBeVisible();
    expect(
      screen.getByRole("heading", { name: "Change mail setup" }),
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
    // Reset needs no step-up, so it stays.
    expect(
      screen.getByRole("button", { name: "Reset to default" }),
    ).toBeVisible();
  });

  it("makes no settings request and says Not available for a non-admin on ?tab=mail", async () => {
    const calls: string[] = [];
    renderApp("/admin/settings?tab=mail", {
      me: makeMe({ global_permissions: ["audit:list"] }),
      folders,
      handlers: [
        http.get(SETTINGS, ({ request }) => {
          calls.push(request.url);
          return HttpResponse.json({});
        }),
      ],
    });
    expect(
      await screen.findByText("Not available at your access level", {}, LOAD),
    ).toBeVisible();
    expect(calls).toEqual([]);
  });

  it("explains a settings answer without mail state", async () => {
    renderApp("/admin/settings?tab=mail", {
      me: admin,
      folders,
      handlers: [
        http.get(SETTINGS, () =>
          HttpResponse.json(
            body({ ...mailSection({}, mailState()), mail: null }),
          ),
        ),
      ],
    });
    expect(
      await screen.findByText("Mail settings are not available.", {}, LOAD),
    ).toBeVisible();
  });

  it("focuses the client secret from the expiry notice", async () => {
    const actor = userEvent.setup();
    open(
      GRAPH_VALUES,
      adminGraph({ days_left: 5, expires_on: "2027-01-10", level: "danger" }),
    );
    await actor.click(
      await screen.findByRole("link", { name: "Replace client secret" }, LOAD),
    );
    expect(
      screen.getByRole("button", { name: "Replace client secret" }),
    ).toHaveFocus();
  });

  it("switches back to Graph and focuses the secret when the draft is on SMTP", async () => {
    const actor = userEvent.setup();
    open(
      GRAPH_VALUES,
      adminGraph({ days_left: 5, expires_on: "2027-01-10", level: "danger" }),
    );
    await actor.click(
      await screen.findByRole("button", { name: "SMTP" }, LOAD),
    );
    await actor.click(
      screen.getByRole("link", { name: "Replace client secret" }),
    );
    await waitFor(() => {
      expect(
        screen.getByRole("button", { name: "Replace client secret" }),
      ).toHaveFocus();
    });
  });
});

describe("every field of the Mail form", () => {
  const capture = () => {
    const sent: { json: Record<string, unknown> | null } = { json: null };
    const handler = http.put(MAIL_URL, async ({ request }) => {
      sent.json = (await request.json()) as Record<string, unknown>;
      return problem(422, "validation-error", {
        errors: [{ pointer: "/body/values/smtp/port", detail: "refused" }],
      });
    });
    return { sent, handler };
  };

  it("sends an edited port, encryption and username, with a fixed port refusal", async () => {
    const actor = userEvent.setup();
    const { sent, handler } = capture();
    open(SMTP_VALUES, adminSmtp(), [handler]);
    const port = await screen.findByLabelText("Port", {}, LOAD);
    await actor.clear(port);
    await actor.type(port, "465");
    const tls = screen.getByRole("combobox", { name: /Encryption/ });
    await actor.selectOptions(tls, "starttls");
    await actor.selectOptions(tls, "implicit");
    const username = screen.getByLabelText("Username");
    await actor.clear(username);
    await actor.type(username, "postmaster");
    await actor.type(screen.getByLabelText("Password"), SECRET);
    await actor.type(screen.getByLabelText("Your password"), PASSWORD);
    await actor.click(
      screen.getByRole("button", { name: "Save mail settings" }),
    );
    expect(await screen.findByText(mailCopy.portError)).toBeVisible();
    expect(sent.json?.values).toMatchObject({
      smtp: { port: 465, tls: "implicit", username: "postmaster" },
    });
  });

  it("sends an edited tenant and client id for Microsoft Graph", async () => {
    const actor = userEvent.setup();
    const { sent, handler } = capture();
    open(GRAPH_VALUES, adminGraph(), [handler]);
    const tenant = await screen.findByLabelText(mailCopy.tenantId, {}, LOAD);
    await actor.clear(tenant);
    await actor.type(tenant, CLIENT);
    const client = screen.getByLabelText(mailCopy.clientId);
    await actor.clear(client);
    await actor.type(client, TENANT);
    await actor.type(
      screen.getByLabelText(mailCopy.secret.graph_client_secret.label),
      SECRET,
    );
    await actor.type(screen.getByLabelText("Your password"), PASSWORD);
    await actor.click(
      screen.getByRole("button", { name: "Save mail settings" }),
    );
    await waitFor(() => {
      expect(sent.json?.values).toMatchObject({
        graph: { tenant_id: CLIENT, client_id: TENANT },
      });
    });
  });

  it("refuses a secret over 256 bytes without sending it", async () => {
    const actor = userEvent.setup();
    const { sent, handler } = capture();
    open(SMTP_VALUES, adminSmtp(), [handler]);
    const host = await screen.findByLabelText("Host", {}, LOAD);
    await actor.type(host, "x");
    fireEvent.change(screen.getByLabelText("Password"), {
      target: { value: "x".repeat(257) },
    });
    await actor.click(
      screen.getByRole("button", { name: "Save mail settings" }),
    );
    expect(await screen.findByText(mailCopy.secret.tooLong)).toBeVisible();
    expect(sent.json).toBeNull();
  });
});

describe("the expiry notice in the Mail tab", () => {
  it.each([
    [31, "none", null],
    [30, "warning", "Entra client secret expires in 30 days"],
    [8, "warning", "Entra client secret expires in 8 days"],
    [7, "danger", "Entra client secret expires in 7 days"],
    [1, "danger", "Entra client secret expires in 1 day"],
    [0, "expired", "Entra client secret has expired"],
    [-3, "expired", "Entra client secret has expired"],
  ] as const)("renders %i days left as %s", async (days, level, title) => {
    open(
      GRAPH_VALUES,
      adminGraph({ days_left: days, expires_on: "2027-01-10", level }),
    );
    await screen.findByRole("heading", { name: "Active setup" }, LOAD);
    if (title === null) {
      expect(screen.queryByText(/Entra client secret/)).toBeNull();
    } else {
      expect(await screen.findByText(title)).toBeVisible();
    }
  });

  it("shows no expiry notice under Helm or Mailpit, where it would be noise", async () => {
    open(GRAPH_VALUES, {
      ...adminGraph({
        days_left: 2,
        expires_on: "2027-01-10",
        level: "danger",
      }),
      mailpit_evaluation: true,
      active_method: "mailpit",
    });
    await screen.findByText("Mailpit evaluation is on.", {}, LOAD);
    expect(screen.queryByText(/Entra client secret/)).toBeNull();
  });
});

describe("the encryption word of a stored server", () => {
  it.each([
    ["none", "smtp.example.test:25 · none"],
    [null, "smtp.example.test:25 · "],
  ])("shows a %s encryption as it came", async (tls, server) => {
    const stored = adminSmtp();
    open(SMTP_VALUES, {
      ...stored,
      active_server: {
        kind: "smtp",
        host: "smtp.example.test",
        port: 25,
        tls: tls as "starttls" | null,
        mailbox: null,
      },
    });
    const card = (
      await screen.findByRole("heading", { name: "Active setup" }, LOAD)
    ).parentElement as HTMLElement;
    // The whole Server fact: host and port, then the encryption word exactly.
    const fact = within(card).getByText("smtp.example.test:25").closest("dd");
    expect(fact?.textContent).toBe(server);
  });
});
