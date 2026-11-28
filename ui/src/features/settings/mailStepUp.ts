// Microsoft re-authentication for the Mail tab (an Entra Global admin confirms a mail change with a
// fresh sign-in). The one-time grant identity hands back lives in a module variable of this tab:
// never in Web Storage, the URL or a query cache, so a reload or another tab starts locked again.
// The only thing written to sessionStorage is the marker that says a re-authentication is under
// way, so the callback page knows whose response it is finishing; it holds no secret.
import type { ApiClient } from "@/api/client";
import type { MailStepUpGrant } from "@/api/types";
import { startEntraStepUp } from "@/auth/msal";
import { tokenStore } from "@/auth/tokenStore";
import type { RuntimeConfig } from "@/config";

/** The sessionStorage key of the "re-authentication pending" marker (the time it started). */
export const MAIL_STEP_UP_PENDING_KEY = "dc-mail-stepup";
/** Where the return lands: the Mail tab, through the normal /redirect.html and /auth/callback. */
export const MAIL_TAB_PATH = "/admin/settings?tab=mail";

// The nonce lives 5 minutes; a marker older than the grant's whole window is a leftover from a
// cancelled sign-in and must never turn a later ordinary sign-in into a re-authentication.
const MARKER_MAX_AGE_MS = 10 * 60 * 1000;

/** Why the tab is locked even though the admin just tried to unlock it. */
export type MailStepUpFailure = "return-failed" | "unavailable";

export type MailStepUpState = {
  /** True while a grant is held (expired or not: the server decides on the save). */
  held: boolean;
  /** The last return that did not unlock the tab; read once by the tab, then cleared. */
  failure: MailStepUpFailure | null;
};

let grant: { value: string; expiresAt: number } | null = null;
let state: MailStepUpState = { held: false, failure: null };
const listeners = new Set<() => void>();

function publish(next: MailStepUpState): void {
  if (next.held === state.held && next.failure === state.failure) return;
  state = next;
  for (const listener of listeners) listener();
}

/** For `useSyncExternalStore`: the snapshot is replaced only when it changes. */
export function mailStepUpState(): MailStepUpState {
  return state;
}

export function subscribeMailStepUp(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** Keeps the grant for this tab; `expiresAt` is epoch milliseconds. */
export function setMailStepUpGrant(value: string, expiresAt: number): void {
  grant = { value, expiresAt };
  publish({ held: true, failure: null });
}

/** The grant to send with a save, or null when none is held or it has expired. */
export function mailStepUpGrant(now: number = Date.now()): string | null {
  return grant !== null && grant.expiresAt > now ? grant.value : null;
}

export function clearMailStepUpGrant(): void {
  grant = null;
  publish({ held: false, failure: state.failure });
}

/** Records that the return did not unlock the tab, for the tab to say so once. */
export function setMailStepUpFailure(failure: MailStepUpFailure): void {
  grant = null;
  publish({ held: false, failure });
}

export function clearMailStepUpFailure(): void {
  publish({ held: state.held, failure: null });
}

/** Test seam: forget the grant, the failure and the marker. */
export function resetMailStepUpForTests(): void {
  grant = null;
  state = { held: false, failure: null };
  window.sessionStorage.removeItem(MAIL_STEP_UP_PENDING_KEY);
}

// A grant belongs to the signed-in admin: when the session ends, it goes too.
tokenStore.subscribe(() => {
  if (tokenStore.get() === null) clearMailStepUpGrant();
});

/** Drops the marker, for example when an ordinary sign-in begins. */
export function clearMailStepUpPending(): void {
  window.sessionStorage.removeItem(MAIL_STEP_UP_PENDING_KEY);
}

/** True once, and only for a marker set within the last 10 minutes; removes it either way. */
export function takeMailStepUpPending(now: number = Date.now()): boolean {
  const raw = window.sessionStorage.getItem(MAIL_STEP_UP_PENDING_KEY);
  window.sessionStorage.removeItem(MAIL_STEP_UP_PENDING_KEY);
  if (raw === null) return false;
  const started = Number(raw);
  return (
    Number.isFinite(started) &&
    now >= started &&
    now - started <= MARKER_MAX_AGE_MS
  );
}

/**
 * Asks identity for a nonce, marks the re-authentication as pending and sends the browser to
 * Microsoft with `prompt=login`. Resolves only when the redirect could not leave (the page is
 * normally gone by then); a refusal of the start call (403 `step-up-unavailable`) rejects before
 * any marker is written.
 */
export async function startMailStepUp(
  api: ApiClient,
  config: RuntimeConfig,
): Promise<void> {
  const { data } = await api.POST(
    "/api/v1/identity/settings/mail/step-up/start",
  );
  if (data === undefined) throw new Error("step-up/start had no body");
  window.sessionStorage.setItem(MAIL_STEP_UP_PENDING_KEY, String(Date.now()));
  try {
    await startEntraStepUp(config, {
      nonce: data.nonce,
      redirect: MAIL_TAB_PATH,
    });
  } catch (error) {
    clearMailStepUpPending();
    throw error;
  }
}

/**
 * Turns the ID token of the finished sign-in into the one-time grant. A plain call, not a
 * mutation: the token must not sit in a mutation cache.
 */
export async function requestMailStepUpGrant(
  api: ApiClient,
  idToken: string,
): Promise<MailStepUpGrant> {
  const { data } = await api.POST("/api/v1/identity/settings/mail/step-up", {
    body: { id_token: idToken },
  });
  if (data === undefined) throw new Error("step-up had no body");
  return data;
}
