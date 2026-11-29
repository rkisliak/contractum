// Every string of the Mail tab, the test-email dialog, the Entra step-up, the expiry notice and the
// "Set my email" field lives here, so wording has one place (and an i18n pass has one place to
// touch). No server text, host, address, response or exception is ever interpolated into a
// message: the outcome texts are fixed and keyed by the closed outcome code.
import type { MailTestOutcome } from "@/api/types";

/** The admin docs page section that explains how to restrict Graph Mail.Send to one mailbox. */
export const MAIL_RUNBOOK_URL =
  "https://rkisliak.github.io/contractum/admin/outgoing-mail/#restrict-graph-mailsend-to-one-mailbox";

/** The admin docs page section that explains how to turn Mailpit evaluation off in Helm. */
export const MAILPIT_SWITCH_URL =
  "https://rkisliak.github.io/contractum/admin/outgoing-mail/#switch-from-mailpit-to-your-mail-server";

export type OutcomeIntent = "success" | "warning";

type OutcomeText = { label: string; text: string };

/**
 * The closed outcome vocabulary: the label is the badge and the Alert title, the text is the Alert
 * body. `mail-unreachable` is identity's own reading when the mail service could not be reached.
 */
export const MAIL_OUTCOME_COPY: Record<MailTestOutcome, OutcomeText> = {
  accepted: {
    label: "Accepted by server",
    text: "The server accepted the message. Delivery is not confirmed: check your inbox.",
  },
  "connection-failed": {
    label: "Could not connect",
    text: "The platform could not connect to the mail server. It may be unreachable, refusing connections, or not allowed by policy. Check the host and port.",
  },
  "tls-failed": {
    label: "Secure connection failed",
    text: "The server's certificate could not be verified or does not match the host name. Check the host name and the encryption setting.",
  },
  "tls-required": {
    label: "Encryption not offered",
    text: "The server does not offer STARTTLS on this port. Choose Implicit TLS or another port.",
  },
  "credentials-rejected": {
    label: "Sign-in rejected",
    text: "The server rejected the username or password. Enter the password again and save.",
  },
  "recipient-refused": {
    label: "Address refused",
    text: "The server refused your address as a recipient.",
  },
  "recipient-deferred": {
    label: "Address deferred",
    text: "The server could not take the message for your address right now. Try again later.",
  },
  "server-rejected": {
    label: "Message rejected",
    text: "The server rejected the message. Check the sender address and the server's rules for this account.",
  },
  "server-busy": {
    label: "Server busy",
    text: "The server asked the platform to try again later.",
  },
  incomplete: {
    label: "Setup incomplete",
    text: "The mail setup is missing a required value.",
  },
  "secret-unreadable": {
    label: "Stored secret cannot be read",
    text: "Enter the password or client secret again and save.",
  },
  "config-unavailable": {
    label: "Mail setup unavailable",
    text: "The mail service could not load its setup. Try again shortly.",
  },
  "smtp-not-configured": {
    label: "Email is not configured",
    text: "The mail service has no server configured on this deployment.",
  },
  "graph-token-refused": {
    label: "Client credentials refused",
    text: "Microsoft refused the tenant ID, client ID or client secret. Check them and that the secret has not expired.",
  },
  "graph-forbidden": {
    label: "Not allowed to send",
    text: "Microsoft refused to send as this mailbox. Check that the app may send as it: Mail.Send with admin consent, or an Exchange RBAC assignment that includes this mailbox. A new restriction can take 30 minutes to 2 hours to apply.",
  },
  "graph-throttled": {
    label: "Microsoft is throttling",
    text: "Microsoft Graph is throttling requests. Try again shortly.",
  },
  "graph-unreachable": {
    label: "Graph not reached",
    text: "The platform could not confirm the result from Microsoft Graph. The message may still have been sent; check the mailbox's Sent Items before trying again.",
  },
  "graph-error": {
    label: "Graph returned an error",
    text: "Microsoft Graph answered with an error.",
  },
  "mail-unreachable": {
    label: "Mail service not reached",
    text: "The platform could not reach the mail service. Try again shortly.",
  },
};

/** Any code outside the closed table (a newer server, a corrupted value) reads as a plain failure. */
export const MAIL_OUTCOME_FALLBACK: OutcomeText = {
  label: "Failed",
  text: "The mail service could not send the message.",
};

const KNOWN_OUTCOMES = new Map<string, OutcomeText>(
  Object.entries(MAIL_OUTCOME_COPY),
);

/** The label, text and intent for an outcome code; an unknown or missing code is "Failed". */
export function outcomeCopy(
  code: string | null | undefined,
): OutcomeText & { intent: OutcomeIntent } {
  const known =
    code === null || code === undefined ? undefined : KNOWN_OUTCOMES.get(code);
  return {
    ...(known ?? MAIL_OUTCOME_FALLBACK),
    intent: code === "accepted" ? "success" : "warning",
  };
}

export type MailPresetId = "custom" | "microsoft-365" | "gmail";

export type MailPreset = {
  id: MailPresetId;
  label: string;
  /** Host, port and encryption a preset fills; null for Custom server, which changes nothing. */
  values: { host: string; port: number; tls: "starttls" | "implicit" } | null;
  /** The hint under the select; null when the preset has none. */
  hint: string | null;
};

export const MAIL_PRESETS: readonly MailPreset[] = [
  { id: "custom", label: "Custom server", values: null, hint: null },
  {
    id: "microsoft-365",
    label: "Microsoft 365 / Exchange Online",
    values: { host: "smtp.office365.com", port: 587, tls: "starttls" },
    hint: "SMTP password sign-in is set per mailbox, and from the end of December 2026 it is off by default for existing Microsoft 365 tenants. An Exchange admin can turn it on again. Microsoft Graph is the recommended choice for Microsoft 365.",
  },
  {
    id: "gmail",
    label: "Google Workspace / Gmail",
    values: { host: "smtp.gmail.com", port: 587, tls: "starttls" },
    hint: "Google may require an app password instead of your account password.",
  },
];

/** The title of an expiry notice: "1 day" reads singular, expired reads in the past tense. */
export function expiryTitle(daysLeft: number): string {
  if (daysLeft <= 0) return "Entra client secret has expired";
  return `Entra client secret expires in ${String(daysLeft)} ${daysLeft === 1 ? "day" : "days"}`;
}

export const mailCopy = {
  tabLabel: "Mail",

  // Buttons and their busy labels.
  save: "Save mail settings",
  saving: "Saving…",
  discard: "Discard changes",
  editSetup: "Edit mail setup",
  openingMicrosoft: "Opening Microsoft sign-in…",
  sendTest: "Send test email",
  sending: "Sending…",
  closeDialog: "Close dialog",
  reset: "Reset to default",
  resetting: "Resetting…",

  // Active setup card.
  activeSetupTitle: "Active setup",
  defaultSetup:
    "Mail uses the default setup from your Helm values. Choose a delivery method below to use your own.",
  fact: {
    method: "Delivery method",
    source: "Source",
    server: "Server",
    lastTest: "Last test",
    lastSend: "Last send",
    secretExpires: "Client secret expires",
  },
  method: {
    smtp: "SMTP",
    graph: "Microsoft Graph",
    mailpit: "Mailpit (evaluation)",
  },
  source: { helm: "Helm", admin: "Admin", default: "Default" },
  encryption: {
    starttls: "STARTTLS",
    implicit: "Implicit TLS",
    implicitOption: "Implicit TLS (SMTPS)",
  },
  never: "Never",
  notRecorded: "Not recorded",
  daysLeft: (days: number) =>
    `${String(days)} ${days === 1 ? "day" : "days"} left`,

  // Notices.
  mailpit: {
    title: "Mailpit evaluation is on.",
    text: "Mail goes to the built-in test inbox, not to real recipients. A setup saved here is kept but not used until Mailpit evaluation is turned off in Helm.",
    link: "Switch from Mailpit to your mail server",
  },
  helmManaged: {
    title: "Helm manages mail.",
    text: "Change it in your Helm values and redeploy. A setup saved here would not be used.",
  },
  helmCardTitle: "Managed in Helm (view only)",
  secretUnreadable: {
    title: "Stored secret cannot be read.",
    text: "This deployment's key for mail secrets is missing or changed. Enter the password or client secret again and save.",
  },
  secretStoreUnavailable: {
    title: "Secrets cannot be stored right now.",
    text: "The key for mail secrets is not available on this deployment. Ask your platform operator to add it. Nothing was changed.",
  },
  helmNow: {
    title: "Helm now manages mail.",
    text: "Nothing was changed. Reload to see the active setup.",
  },
  reload: "Reload settings",
  saved: {
    title: "Mail settings saved.",
    text: "New mail uses them at once; no restart is needed.",
  },
  resetDone: "Mail is back to the default setup.",

  // Delivery method, presets and the SMTP card.
  deliveryMethod: "Delivery method",
  methodSwitchHelper:
    "Saving one method removes the stored secret of the other.",
  smtpCardTitle: "SMTP server",
  graphCardTitle: "Microsoft Graph",
  preset: "Provider preset",
  host: "Host",
  port: "Port",
  portHelper:
    "Only ports your platform allows can be used (by default 25, 465, 587 and 2525).",
  encryptionLabel: "Encryption",
  username: "Username",
  fieldRequired: "Enter a value.",
  stateMissing: {
    title: "Mail settings are not available.",
    text: "The settings answer carries no mail state. Reload to try again.",
  },
  hostError:
    "This host could not be used. Check the name, or ask your platform operator whether it is allowed.",
  portError: "This port is not allowed.",

  // Microsoft Graph card.
  tenantId: "Tenant ID",
  tenantIdHelper: "The Directory (tenant) ID of the app registration.",
  clientId: "Client ID",
  clientIdHelper:
    "The Application (client) ID. Use an app registration for mail only, not the one used for directory lookups.",
  expiryField: "Client secret expiry",
  expiryHelper: "Used only to warn you 30 and 7 days before it expires.",
  expiryHelperEmpty: "No expiry date is recorded, so no warning will appear.",
  mailbox: "Sender mailbox",
  mailboxHelper: "Mail is always sent from this mailbox.",
  graphRbac: {
    title: "Restrict Graph to this mailbox",
    text: "Mail.Send lets this app send as any mailbox in your tenant unless you restrict it. Restrict it to this one mailbox with Exchange RBAC for Applications and remove any tenant-wide Mail.Send consent. A new restriction can take 30 minutes to 2 hours to apply.",
    link: "Restrict Graph Mail.Send to one mailbox",
  },

  // Secret field.
  secret: {
    notSet: "Not set",
    set: "Set",
    enterAgain: "Enter it again",
    required: "Required.",
    stored: "Stored encrypted. It cannot be shown again.",
    reenter:
      "You changed the server, sign-in details or mailbox, so enter this again. The stored value is never sent to a new destination.",
    tooLong: "The secret can be at most 256 bytes.",
    empty: "Enter a value or keep the current one.",
    smtp_password: {
      label: "Password",
      replace: "Replace password",
      replacing: "New password",
      keep: "Keep current password",
    },
    graph_client_secret: {
      label: "Client secret",
      replace: "Replace client secret",
      replacing: "New client secret",
      keep: "Keep current client secret",
    },
  },

  // Save flow, local admin.
  confirmCardTitle: "Confirm it's you",
  yourPassword: "Your password",
  yourPasswordHelper:
    "Needed to change the server, sign-in details or mailbox.",
  passwordRequired:
    "Enter your password to change the server, sign-in details or mailbox.",
  wrongPassword: "That password is not correct.",

  // Save flow, Entra admin.
  changeSetupCardTitle: "Change mail setup",
  entraLocked:
    "You sign in with Microsoft. Microsoft asks you to sign in again before you can change mail settings.",
  entraUnlocked: {
    title: "You confirmed it's you.",
    text: "Make your changes now. If this takes too long, Microsoft asks you again when you save.",
  },
  entraGrantInvalid: {
    title: "Sign in again to save.",
    text: "Microsoft needs to confirm it's you again. Typed secrets are not kept when you sign in again.",
  },
  entraReturnFailed: {
    title: "Sign-in again was not completed.",
    text: "Nothing was changed. Try again.",
  },
  entraUnavailable: {
    title: "Re-authentication is not available.",
    text: "Mail settings cannot be changed for your account here. A Global admin with a local account can change them.",
  },

  // Test-email dialog.
  testDialog: {
    title: "Send a test email",
    description:
      "Sends one short message with the saved setup to your own address. Unsaved changes are not tested.",
    body: "It goes to your own address.",
    sentTo: (address: string) => `Sent to ${address}`,
    unsaved: {
      title: "You have unsaved changes",
      text: "The test uses the saved setup.",
    },
    mailpit:
      "Mailpit evaluation is on, so the message goes to the built-in test inbox.",
    noAddressLocal: {
      title: "Your account has no email address.",
      text: "Set your email address, then send the test again.",
      link: "Set my email",
    },
    addressUnusableLocal: {
      title: "Your email address cannot be used.",
      text: "The mail service does not accept the address in your profile. Set a different one, then send the test again.",
      link: "Change my email",
    },
    close: "Close",
    noAddressEntra: {
      title: "Your Microsoft sign-in name is not an email address.",
      text: "There is nowhere to send the test. A Global admin with a local account can send it.",
    },
    rateLimited: {
      title: "Too many test emails.",
      /** `wait` is "later", "in N seconds" or "in about N minutes". */
      text: (wait: string) => `Try again ${wait}.`,
    },
  },

  // Reset confirmation.
  resetConfirm: {
    title: "Reset mail to default?",
    body: "This removes the saved mail setup and its stored password or client secret. Mail goes back to the default from your Helm values.",
    confirm: "Reset mail to default",
    cancel: "Keep my setup",
  },

  // Expiry notice.
  expiry: {
    replaceBefore: (date: string) => `on ${date}. Replace it before then.`,
    replaceNow: (date: string) => `on ${date}. Replace it now.`,
    expired:
      "Mail through Microsoft Graph will fail until you replace the secret.",
    replaceLink: "Replace client secret",
  },

  // Notifications tab cross-reference.
  senderNotUsed: {
    title: "Sender address is not used.",
    text: "Mail is sent through Microsoft Graph, so the sender address below is not used. Messages go out from the mailbox on the Mail tab.",
    link: "Open the Mail tab",
  },

  // "Set my email" on the Profile card.
  profileEmail: {
    label: "Email address",
    helper:
      "Used as the address for test emails you send from Settings > Mail.",
    saved: "Email address saved.",
  },
} as const;
