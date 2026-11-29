// The in-memory grant store and the pending marker of the Microsoft re-authentication.
import { afterEach, describe, expect, it, vi } from "vitest";
import { createApiClient } from "@/api/client";
import { tokenStore } from "@/auth/tokenStore";
import { http, HttpResponse, server } from "@/test/msw";
import { testConfig } from "@/test/renderApp";
import {
  clearMailStepUpFailure,
  clearMailStepUpGrant,
  MAIL_STEP_UP_PENDING_KEY,
  mailStepUpGrant,
  mailStepUpState,
  requestMailStepUpGrant,
  resetMailStepUpForTests,
  setMailStepUpFailure,
  setMailStepUpGrant,
  startMailStepUp,
  subscribeMailStepUp,
  takeMailStepUpPending,
} from "./mailStepUp";

const msal = vi.hoisted(() => ({ startEntraStepUp: vi.fn() }));
vi.mock("@/auth/msal", async (original) => ({
  ...(await original<typeof import("@/auth/msal")>()),
  startEntraStepUp: msal.startEntraStepUp,
}));

const START = "*/api/v1/identity/settings/mail/step-up/start";
const STEP_UP = "*/api/v1/identity/settings/mail/step-up";
const config = { ...testConfig, entraEnabled: true };

/** Every key and value of a Web Storage area as one string. */
function storageText(storage: Storage): string {
  const parts: string[] = [];
  for (let index = 0; index < storage.length; index += 1) {
    const key = storage.key(index);
    if (key !== null) parts.push(key, storage.getItem(key) ?? "");
  }
  return parts.join("\n");
}

afterEach(() => {
  resetMailStepUpForTests();
  tokenStore.clear();
  msal.startEntraStepUp.mockReset();
});

describe("the grant", () => {
  it("is held until it expires, and an expired one is never returned", () => {
    setMailStepUpGrant("g-1", 10_000);
    expect(mailStepUpGrant(9_999)).toBe("g-1");
    expect(mailStepUpGrant(10_000)).toBeNull();
    expect(mailStepUpState().held).toBe(true);
  });

  it("is cleared by clear, by a failure and when the session ends", () => {
    setMailStepUpGrant("g-1", Date.now() + 60_000);
    clearMailStepUpGrant();
    expect(mailStepUpGrant()).toBeNull();
    setMailStepUpGrant("g-2", Date.now() + 60_000);
    setMailStepUpFailure("unavailable");
    expect(mailStepUpGrant()).toBeNull();
    expect(mailStepUpState()).toEqual({ held: false, failure: "unavailable" });
    setMailStepUpGrant("g-3", Date.now() + 60_000);
    expect(mailStepUpState().failure).toBeNull();
    tokenStore.set("t", 900);
    tokenStore.clear();
    expect(mailStepUpState().held).toBe(false);
  });

  it("tells subscribers once per change and keeps the snapshot stable otherwise", () => {
    const seen = vi.fn();
    const stop = subscribeMailStepUp(seen);
    const before = mailStepUpState();
    clearMailStepUpGrant();
    clearMailStepUpFailure();
    expect(mailStepUpState()).toBe(before);
    expect(seen).not.toHaveBeenCalled();
    setMailStepUpGrant("g", Date.now() + 1000);
    expect(seen).toHaveBeenCalledTimes(1);
    stop();
    clearMailStepUpGrant();
    expect(seen).toHaveBeenCalledTimes(1);
  });

  it("never reaches Web Storage", () => {
    setMailStepUpGrant("grant-canary", Date.now() + 60_000);
    expect(storageText(window.sessionStorage)).not.toContain("grant-canary");
    expect(storageText(window.localStorage)).not.toContain("grant-canary");
  });
});

describe("the pending marker", () => {
  it("is taken once, only when recent", () => {
    window.sessionStorage.setItem(MAIL_STEP_UP_PENDING_KEY, "1000");
    expect(takeMailStepUpPending(1000 + 9 * 60_000)).toBe(true);
    expect(takeMailStepUpPending(1000 + 9 * 60_000)).toBe(false);
  });

  it.each([
    ["too old", "1000", 1000 + 10 * 60_000 + 1],
    ["from the future", "5000", 1000],
    ["not a number", "yes", 1000],
  ])("refuses and removes a marker that is %s", (_name, raw, now) => {
    window.sessionStorage.setItem(MAIL_STEP_UP_PENDING_KEY, raw);
    expect(takeMailStepUpPending(now)).toBe(false);
    expect(window.sessionStorage.getItem(MAIL_STEP_UP_PENDING_KEY)).toBeNull();
  });
});

describe("startMailStepUp", () => {
  it("hands the nonce to Microsoft only after marking the return", async () => {
    server.use(
      http.post(START, () =>
        HttpResponse.json({ nonce: "n-1", expires_at: "2026-11-28T10:05:00Z" }),
      ),
    );
    let markerAtRedirect: string | null = null;
    msal.startEntraStepUp.mockImplementation(() => {
      markerAtRedirect = window.sessionStorage.getItem(
        MAIL_STEP_UP_PENDING_KEY,
      );
      return Promise.resolve();
    });
    await startMailStepUp(createApiClient(config), config);
    expect(markerAtRedirect).not.toBeNull();
    expect(msal.startEntraStepUp).toHaveBeenCalledWith(config, {
      nonce: "n-1",
      redirect: "/admin/settings?tab=mail",
    });
  });

  it("writes no marker when identity refuses the start", async () => {
    server.use(
      http.post(START, () =>
        HttpResponse.json(
          {
            type: "urn:dc:problem:step-up-unavailable",
            title: "No",
            status: 403,
          },
          {
            status: 403,
            headers: { "Content-Type": "application/problem+json" },
          },
        ),
      ),
    );
    await expect(
      startMailStepUp(createApiClient(config), config),
    ).rejects.toBeDefined();
    expect(window.sessionStorage.getItem(MAIL_STEP_UP_PENDING_KEY)).toBeNull();
    expect(msal.startEntraStepUp).not.toHaveBeenCalled();
  });

  it("removes the marker when the redirect cannot leave", async () => {
    server.use(
      http.post(START, () =>
        HttpResponse.json({ nonce: "n-1", expires_at: "2026-11-28T10:05:00Z" }),
      ),
    );
    msal.startEntraStepUp.mockRejectedValue(new Error("blocked"));
    await expect(
      startMailStepUp(createApiClient(config), config),
    ).rejects.toThrow("blocked");
    expect(window.sessionStorage.getItem(MAIL_STEP_UP_PENDING_KEY)).toBeNull();
  });
});

describe("requestMailStepUpGrant", () => {
  it("posts only the ID token and returns the grant", async () => {
    const bodies: unknown[] = [];
    server.use(
      http.post(STEP_UP, async ({ request }) => {
        bodies.push(await request.json());
        return HttpResponse.json({
          grant: "g-9",
          expires_at: "2026-11-28T10:10:00Z",
        });
      }),
    );
    const out = await requestMailStepUpGrant(createApiClient(config), "idt");
    expect(bodies).toEqual([{ id_token: "idt" }]);
    expect(out.grant).toBe("g-9");
  });
});
