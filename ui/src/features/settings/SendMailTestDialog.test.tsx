// The test-email dialog of the Mail tab: one request with no recipient, a fixed result Alert for
// every outcome (accepted means accepted by the server, never delivered), the refusals that come
// before sending, the rate limit, and the refresh of "Last test" on close. The API is stubbed.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";
import type { MailState, MailTestOut, SettingsSection } from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import { http, HttpResponse } from "@/test/msw";
import { makeMe, renderApp } from "@/test/renderApp";
import {
  admin,
  folders,
  LOAD,
  problem,
  settingsBody,
  SETTINGS,
} from "@/test/settings-fixtures";
import { MAIL_OUTCOME_COPY } from "./mailCopy";

afterEach(() => {
  tokenStore.clear();
  window.sessionStorage.clear();
});

const TEST_URL = "*/api/v1/identity/settings/mail/test";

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

const VALUES = {
  provider: "smtp",
  smtp: {
    host: "smtp.example.test",
    port: 587,
    tls: "starttls",
    username: "u",
  },
  graph: null,
};

function section(mail: MailState): SettingsSection {
  return {
    section: "mail",
    values: VALUES,
    defaults: {},
    defaults_source: "built-in",
    revision: 3,
    etag: '"mail-r3"',
    updated_at: null,
    updated_by: null,
    mail,
  };
}

function open(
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
        HttpResponse.json({ ...settingsBody(), sections: [section(mail)] }),
      ),
    ],
  });
}

async function openDialog(actor: ReturnType<typeof userEvent.setup>) {
  const button = await screen.findByRole(
    "button",
    { name: "Send test email" },
    LOAD,
  );
  await actor.click(button);
  return screen.findByRole("dialog", { name: "Send a test email" });
}

const answer = (body: Partial<MailTestOut>) =>
  http.post(TEST_URL, () =>
    HttpResponse.json({
      outcome: "accepted",
      sent_to: null,
      tested_at: "2026-11-28T10:00:00Z",
      ...body,
    }),
  );

describe("the test-email dialog", () => {
  it("opens from the Active setup card with no recipient field and the saved-setup description", async () => {
    const actor = userEvent.setup();
    open(mailState());
    const card = (
      await screen.findByRole("heading", { name: "Active setup" }, LOAD)
    ).parentElement as HTMLElement;
    expect(
      within(card).getByRole("button", { name: "Send test email" }),
    ).toBeVisible();
    const dialog = await openDialog(actor);
    expect(
      within(dialog).getByText(
        "Sends one short message with the saved setup to your own address. Unsaved changes are not tested.",
      ),
    ).toBeVisible();
    expect(within(dialog).queryByRole("textbox")).toBeNull();
    expect(within(dialog).queryByText("You have unsaved changes")).toBeNull();
    expect(within(dialog).getByRole("button", { name: "Close" })).toBeVisible();
    expect(
      within(dialog).getByRole("button", { name: "Send test email" }),
    ).toBeVisible();
  });

  it("sends once with an empty body and shows Accepted by server with the own address", async () => {
    const actor = userEvent.setup();
    const bodies: unknown[] = [];
    open(mailState(), [
      http.post(TEST_URL, async ({ request }) => {
        bodies.push(await request.json());
        return HttpResponse.json({
          outcome: "accepted",
          sent_to: "admin@example.test",
          tested_at: "2026-11-28T10:00:00Z",
        });
      }),
    ]);
    const dialog = await openDialog(actor);
    await actor.click(
      within(dialog).getByRole("button", { name: "Send test email" }),
    );
    expect(await within(dialog).findByText("Accepted by server")).toBeVisible();
    expect(
      within(dialog).getByText("Sent to admin@example.test"),
    ).toBeVisible();
    expect(bodies).toEqual([{}]);
    expect(dialog.textContent).not.toMatch(/delivered/i);
    expect(dialog.textContent).toContain("Delivery is not confirmed");
  });

  const failures = Object.entries(MAIL_OUTCOME_COPY).filter(
    ([code]) => code !== "accepted",
  );
  it.each(failures)(
    "draws %s as a warning with its fixed text and no address",
    async (code, copy) => {
      const actor = userEvent.setup();
      open(mailState(), [
        answer({ outcome: code as MailTestOut["outcome"], sent_to: null }),
      ]);
      const dialog = await openDialog(actor);
      await actor.click(
        within(dialog).getByRole("button", { name: "Send test email" }),
      );
      expect(await within(dialog).findByText(copy.label)).toBeVisible();
      expect(within(dialog).getByText(copy.text)).toBeVisible();
      expect(within(dialog).queryByText(/^Sent to /)).toBeNull();
    },
  );

  it("reads an outcome outside the closed set as Failed", async () => {
    const actor = userEvent.setup();
    open(mailState(), [
      http.post(TEST_URL, () =>
        HttpResponse.json({
          outcome: "volcano-erupted",
          sent_to: "leak@example.test",
          tested_at: "2026-11-28T10:00:00Z",
        }),
      ),
    ]);
    const dialog = await openDialog(actor);
    await actor.click(
      within(dialog).getByRole("button", { name: "Send test email" }),
    );
    expect(await within(dialog).findByText("Failed")).toBeVisible();
    expect(dialog.textContent).not.toContain("volcano-erupted");
    expect(dialog.textContent).not.toContain("leak@example.test");
  });

  it("sends a local admin without an email to the profile", async () => {
    const actor = userEvent.setup();
    open(mailState(), [
      http.post(TEST_URL, () => problem(409, "mail-test-no-address")),
    ]);
    const dialog = await openDialog(actor);
    await actor.click(
      within(dialog).getByRole("button", { name: "Send test email" }),
    );
    expect(
      await within(dialog).findByText("Your account has no email address."),
    ).toBeVisible();
    expect(
      within(dialog).getByRole("link", { name: "Set my email" }),
    ).toHaveAttribute("href", expect.stringContaining("/account/profile"));
  });

  it("says a local profile address cannot be used, with a link to change it", async () => {
    const actor = userEvent.setup();
    open(mailState(), [
      http.post(TEST_URL, () => problem(409, "mail-test-address-unusable")),
    ]);
    const dialog = await openDialog(actor);
    await actor.click(
      within(dialog).getByRole("button", { name: "Send test email" }),
    );
    expect(
      await within(dialog).findByText("Your email address cannot be used."),
    ).toBeVisible();
    expect(
      within(dialog).getByRole("link", { name: "Change my email" }),
    ).toBeVisible();
  });

  it("tells an Entra admin whose sign-in name is not an email there is nowhere to send", async () => {
    const actor = userEvent.setup();
    open(
      mailState(),
      [http.post(TEST_URL, () => problem(409, "mail-test-address-unusable"))],
      makeMe({ ...admin, idp: "entra" }),
    );
    const dialog = await openDialog(actor);
    await actor.click(
      within(dialog).getByRole("button", { name: "Send test email" }),
    );
    expect(
      await within(dialog).findByText(
        "Your Microsoft sign-in name is not an email address.",
      ),
    ).toBeVisible();
    expect(within(dialog).queryByRole("link")).toBeNull();
  });

  it("shows the rate limit with the wait from the problem", async () => {
    const actor = userEvent.setup();
    open(mailState(), [
      http.post(TEST_URL, () =>
        problem(429, "too-many-attempts", { retry_after_s: 90 }),
      ),
    ]);
    const dialog = await openDialog(actor);
    await actor.click(
      within(dialog).getByRole("button", { name: "Send test email" }),
    );
    expect(
      await within(dialog).findByText("Too many test emails."),
    ).toBeVisible();
    expect(within(dialog).getByText("Try again in 90 seconds.")).toBeVisible();
  });

  it("shows any other problem through the shared problem alert", async () => {
    const actor = userEvent.setup();
    open(mailState(), [http.post(TEST_URL, () => problem(500, "internal"))]);
    const dialog = await openDialog(actor);
    await actor.click(
      within(dialog).getByRole("button", { name: "Send test email" }),
    );
    await waitFor(() => {
      expect(within(dialog).getByRole("alert")).toBeVisible();
    });
  });

  it("adds the unsaved-changes line only when the draft differs", async () => {
    const actor = userEvent.setup();
    open(mailState());
    const host = await screen.findByLabelText("Host", {}, LOAD);
    await actor.type(host, "x");
    const dialog = await openDialog(actor);
    expect(within(dialog).getByText("You have unsaved changes")).toBeVisible();
    expect(
      within(dialog).getByText("The test uses the saved setup."),
    ).toBeVisible();
  });

  it("adds the Mailpit line when Mailpit evaluation is on", async () => {
    const actor = userEvent.setup();
    open(mailState({ mailpit_evaluation: true, active_method: "mailpit" }));
    const dialog = await openDialog(actor);
    expect(
      within(dialog).getByText(
        "Mailpit evaluation is on, so the message goes to the built-in test inbox.",
      ),
    ).toBeVisible();
  });

  it("resets on close, refreshes Last test after a test and returns focus to the button", async () => {
    const actor = userEvent.setup();
    let reads = 0;
    renderApp("/admin/settings?tab=mail", {
      me: admin,
      folders,
      handlers: [
        answer({ outcome: "tls-failed" }),
        http.get(SETTINGS, () => {
          reads += 1;
          return HttpResponse.json({
            ...settingsBody(),
            sections: [
              section(
                mailState(
                  reads > 1
                    ? {
                        last_test: {
                          outcome: "tls-failed",
                          at: "2026-11-28T10:00:00Z",
                        },
                      }
                    : {},
                ),
              ),
            ],
          });
        }),
      ],
    });
    const dialog = await openDialog(actor);
    await actor.click(
      within(dialog).getByRole("button", { name: "Send test email" }),
    );
    await within(dialog).findByText("Secure connection failed");
    await actor.click(within(dialog).getByRole("button", { name: "Close" }));
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    const card = screen.getByRole("heading", { name: "Active setup" })
      .parentElement as HTMLElement;
    expect(
      await within(card).findByText("Secure connection failed"),
    ).toBeVisible();
    const button = within(card).getByRole("button", {
      name: "Send test email",
    });
    await waitFor(() => {
      expect(button).toHaveFocus();
    });
    // Opening again shows a fresh dialog.
    await actor.click(button);
    const again = await screen.findByRole("dialog", {
      name: "Send a test email",
    });
    expect(within(again).queryByText("Secure connection failed")).toBeNull();
  });

  it("refreshes Last test when the dialog was closed while the test was still running", async () => {
    const actor = userEvent.setup();
    let reads = 0;
    let answerTest: () => void = () => undefined;
    const answered = new Promise<void>((resolve) => {
      answerTest = resolve;
    });
    renderApp("/admin/settings?tab=mail", {
      me: admin,
      folders,
      handlers: [
        http.post(TEST_URL, async () => {
          await answered;
          return HttpResponse.json({
            outcome: "tls-failed",
            sent_to: null,
            tested_at: "2026-11-28T10:00:00Z",
          });
        }),
        http.get(SETTINGS, () => {
          reads += 1;
          return HttpResponse.json({
            ...settingsBody(),
            sections: [
              section(
                mailState(
                  reads > 1
                    ? {
                        last_test: {
                          outcome: "tls-failed",
                          at: "2026-11-28T10:00:00Z",
                        },
                      }
                    : {},
                ),
              ),
            ],
          });
        }),
      ],
    });
    const dialog = await openDialog(actor);
    await actor.click(
      within(dialog).getByRole("button", { name: "Send test email" }),
    );
    await actor.click(within(dialog).getByRole("button", { name: "Close" }));
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    const before = reads;
    answerTest();
    const card = screen.getByRole("heading", { name: "Active setup" })
      .parentElement as HTMLElement;
    expect(
      await within(card).findByText("Secure connection failed"),
    ).toBeVisible();
    expect(reads).toBeGreaterThan(before);
  });

  it("does not refresh the settings when nothing was sent", async () => {
    const actor = userEvent.setup();
    let reads = 0;
    renderApp("/admin/settings?tab=mail", {
      me: admin,
      folders,
      handlers: [
        http.get(SETTINGS, () => {
          reads += 1;
          return HttpResponse.json({
            ...settingsBody(),
            sections: [section(mailState())],
          });
        }),
      ],
    });
    const dialog = await openDialog(actor);
    const before = reads;
    await actor.click(within(dialog).getByRole("button", { name: "Close" }));
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    expect(reads).toBe(before);
  });

  it("stays available under Helm management and when the mail service is unreachable", async () => {
    const actor = userEvent.setup();
    open(
      mailState({
        managed_by_helm: true,
        source: "helm",
        mail_service_reachable: false,
        helm_smtp: {
          host: "smtp.helm.test",
          port: 465,
          tls: "implicit",
          username: null,
          password_set: false,
        },
      }),
      [answer({ outcome: "mail-unreachable" })],
    );
    const dialog = await openDialog(actor);
    await actor.click(
      within(dialog).getByRole("button", { name: "Send test email" }),
    );
    expect(
      await within(dialog).findByText("Mail service not reached"),
    ).toBeVisible();
  });
});
