// The editable draft of the Mail tab and the pure rules around it: reading the stored values,
// which fields a stored secret is bound to (MAIL-05), the provider presets, and the request body.
// Typed secrets and the admin's password are not part of the draft: they live in the tab's own
// state so they can be cleared on their own. Nothing here touches the network or the DOM.
import type { MailSettingsIn } from "@/api/types";
import { MAIL_PRESETS, type MailPresetId } from "./mailCopy";

export type MailMethod = "smtp" | "graph";
export type TlsMode = "starttls" | "implicit";
export type SecretSlotName = "smtp_password" | "graph_client_secret";

export type MailDraft = {
  method: MailMethod;
  host: string;
  port: string;
  tls: TlsMode;
  username: string;
  tenantId: string;
  clientId: string;
  mailbox: string;
  /** A date (`YYYY-MM-DD`) or empty. */
  expiry: string;
};

export const BLANK_DRAFT: MailDraft = {
  method: "smtp",
  host: "",
  port: "587",
  tls: "starttls",
  username: "",
  tenantId: "",
  clientId: "",
  mailbox: "",
  expiry: "",
};

export const SLOT_OF: Record<MailMethod, SecretSlotName> = {
  smtp: "smtp_password",
  graph: "graph_client_secret",
};

export const MAX_SECRET_BYTES = 256;

const encoder = new TextEncoder();

export function tooLong(secret: string): boolean {
  return encoder.encode(secret).length > MAX_SECRET_BYTES;
}

function record(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null
    ? (value as Record<string, unknown>)
    : null;
}

function text(value: unknown): string {
  return typeof value === "string" ? value : "";
}

/** The stored provider of the section's values, or null when nothing is stored. */
export function storedProvider(
  values: Record<string, unknown>,
): MailMethod | null {
  return values.provider === "smtp" || values.provider === "graph"
    ? values.provider
    : null;
}

/** The draft a section's stored values give; the blank draft for what is not stored. */
export function draftOf(values: Record<string, unknown>): MailDraft {
  const smtp = record(values.smtp);
  const graph = record(values.graph);
  return {
    method: storedProvider(values) ?? BLANK_DRAFT.method,
    host: text(smtp?.host),
    port: typeof smtp?.port === "number" ? String(smtp.port) : BLANK_DRAFT.port,
    tls: smtp?.tls === "implicit" ? "implicit" : BLANK_DRAFT.tls,
    username: text(smtp?.username),
    tenantId: text(graph?.tenant_id),
    clientId: text(graph?.client_id),
    mailbox: text(graph?.mailbox),
    expiry: text(graph?.secret_expires_at),
  };
}

export function sameDraft(a: MailDraft, b: MailDraft): boolean {
  return (Object.keys(a) as (keyof MailDraft)[]).every(
    (key) => a[key] === b[key],
  );
}

/** The preset whose host, port and encryption equal the draft's; "custom" when none does. */
export function presetOf(draft: MailDraft): MailPresetId {
  const found = MAIL_PRESETS.find(
    (preset) =>
      preset.values !== null &&
      preset.values.host === draft.host.trim() &&
      String(preset.values.port) === draft.port.trim() &&
      preset.values.tls === draft.tls,
  );
  return found?.id ?? "custom";
}

/** A preset fills host, port and encryption and nothing else; Custom server changes nothing. */
export function applyPreset(draft: MailDraft, id: MailPresetId): MailDraft {
  const values = MAIL_PRESETS.find((preset) => preset.id === id)?.values;
  return values === null || values === undefined
    ? draft
    : {
        ...draft,
        host: values.host,
        port: String(values.port),
        tls: values.tls,
      };
}

/**
 * True when the draft names another destination than the stored setup: another provider, or a
 * changed host, port, encryption, user name (SMTP), or tenant, client id or mailbox (Graph). A
 * stored secret is bound to those fields, so this is what asks for the secret again and for the
 * admin's confirmation.
 */
export function destinationChanged(
  draft: MailDraft,
  stored: MailDraft,
  provider: MailMethod | null,
): boolean {
  if (provider !== draft.method) return true;
  if (draft.method === "smtp") {
    return (
      draft.host.trim() !== stored.host ||
      draft.port.trim() !== stored.port ||
      draft.tls !== stored.tls ||
      draft.username.trim() !== stored.username
    );
  }
  return (
    draft.tenantId.trim() !== stored.tenantId ||
    draft.clientId.trim() !== stored.clientId ||
    draft.mailbox.trim() !== stored.mailbox
  );
}

export type DraftErrors = Partial<
  Record<
    | "host"
    | "port"
    | "username"
    | "tenantId"
    | "clientId"
    | "mailbox"
    | "expiry",
    string
  >
>;

const PORT = /^\d{1,5}$/;

export function portValid(port: string): boolean {
  if (!PORT.test(port.trim())) return false;
  const value = Number(port.trim());
  return value >= 1 && value <= 65_535;
}

function smtpTarget(draft: MailDraft) {
  return {
    host: draft.host.trim(),
    port: Number(draft.port.trim()),
    tls: draft.tls,
    username: draft.username.trim(),
  };
}

function graphTarget(draft: MailDraft) {
  return {
    tenant_id: draft.tenantId.trim(),
    client_id: draft.clientId.trim(),
    mailbox: draft.mailbox.trim(),
    secret_expires_at: draft.expiry === "" ? null : draft.expiry,
  };
}

const smtpComplete = (draft: MailDraft) =>
  draft.host.trim() !== "" &&
  draft.username.trim() !== "" &&
  portValid(draft.port);

const graphComplete = (draft: MailDraft) =>
  draft.tenantId.trim() !== "" &&
  draft.clientId.trim() !== "" &&
  draft.mailbox.trim() !== "";

/** The required values of the chosen method that are still empty, as field errors. */
export function missingFields(
  draft: MailDraft,
  required: string,
  portMessage: string,
): DraftErrors {
  const errors: DraftErrors = {};
  if (draft.method === "smtp") {
    if (draft.host.trim() === "") errors.host = required;
    if (!portValid(draft.port)) errors.port = portMessage;
    if (draft.username.trim() === "") errors.username = required;
  } else {
    if (draft.tenantId.trim() === "") errors.tenantId = required;
    if (draft.clientId.trim() === "") errors.clientId = required;
    if (draft.mailbox.trim() === "") errors.mailbox = required;
  }
  return errors;
}

/**
 * The save body. The chosen method's target is always sent. The other method's target is kept as
 * a draft only when it is complete (a half-typed one is not stored), and its secret is never sent.
 * `secret` is the text typed for the chosen method's slot; an empty one is left out, which keeps
 * the stored secret. The password (local admin) and the Microsoft re-authentication grant (Entra
 * admin) each go out only when given.
 */
export function buildBody(
  draft: MailDraft,
  secret: string,
  currentPassword: string,
  stepUpGrant = "",
): MailSettingsIn {
  const smtp =
    draft.method === "smtp" || smtpComplete(draft) ? smtpTarget(draft) : null;
  const graph =
    draft.method === "graph" || graphComplete(draft)
      ? graphTarget(draft)
      : null;
  return {
    values: { provider: draft.method, smtp, graph },
    secrets: secret === "" ? {} : { [SLOT_OF[draft.method]]: secret },
    ...(currentPassword === "" ? {} : { current_password: currentPassword }),
    ...(stepUpGrant === "" ? {} : { step_up_grant: stepUpGrant }),
  };
}

/** JSON Pointers a 422 may carry for the mail save, mapped to the tab's field names. */
export const FIELD_POINTERS: Record<string, string> = {
  "/body/values/smtp/host": "host",
  "/body/values/smtp/port": "port",
  "/body/values/smtp/username": "username",
  "/body/values/smtp/tls": "tls",
  "/body/values/graph/tenant_id": "tenantId",
  "/body/values/graph/client_id": "clientId",
  "/body/values/graph/mailbox": "mailbox",
  "/body/values/graph/secret_expires_at": "expiry",
  "/secrets/smtp_password": "smtp_password",
  "/secrets/graph_client_secret": "graph_client_secret",
  "/body/secrets/smtp_password": "smtp_password",
  "/body/secrets/graph_client_secret": "graph_client_secret",
};
