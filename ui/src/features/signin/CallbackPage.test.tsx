// /auth/callback with MSAL mocked (UI-SPEC 7.2): ?start=1 begins the redirect, a completed
// redirect adopts the token and lands on the target after GET /me, a refused principal ends on
// the failure card with the API's problem, and a slow callback offers a way back.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { StrictMode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createApiClient } from "@/api/client";
import { createSession } from "@/auth/session";
import { tokenStore } from "@/auth/tokenStore";
import { createAppRouter } from "@/router";
import { makeMe, testConfig } from "@/test/renderApp";
import { resetCallbackForTests } from "./CallbackPage";
import { http, HttpResponse, server } from "@/test/msw";
import {
  MAIL_STEP_UP_PENDING_KEY,
  mailStepUpGrant,
  mailStepUpState,
  resetMailStepUpForTests,
} from "@/features/settings/mailStepUp";

const msal = vi.hoisted(() => ({
  startEntraSignIn: vi.fn(() => Promise.resolve()),
  completeEntraSignIn: vi.fn(),
  completeEntraStepUp: vi.fn(),
}));
vi.mock("@/auth/msal", async (original) => ({
  ...(await original<typeof import("@/auth/msal")>()),
  startEntraSignIn: msal.startEntraSignIn,
  completeEntraSignIn: msal.completeEntraSignIn,
  completeEntraStepUp: msal.completeEntraStepUp,
}));

const config = { ...testConfig, entraEnabled: true, entraClientId: "ui-alice" };

function mount(
  path: string,
  { entraEnabled = true, strict = false, before = [] as string[] } = {},
) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const pageConfig = { ...config, entraEnabled };
  const api = createApiClient(pageConfig);
  const session = createSession(api, { navigate: () => undefined });
  const context = { config: pageConfig, queryClient, api, session };
  const router = createAppRouter(context);
  router.update({
    context,
    history: createMemoryHistory({
      initialEntries: [...before, path],
      initialIndex: before.length,
    }),
  });
  const app = (
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  );
  render(strict ? <StrictMode>{app}</StrictMode> : app);
  return { router, session };
}

afterEach(() => {
  resetCallbackForTests();
  tokenStore.clear();
  vi.useRealTimers();
  msal.startEntraSignIn.mockClear();
  msal.completeEntraSignIn.mockReset();
  msal.completeEntraStepUp.mockReset();
  resetMailStepUpForTests();
  window.localStorage.clear();
});

describe("the Entra callback", () => {
  it("starts the redirect with the target", async () => {
    mount("/auth/callback?start=1&redirect=%2Fcontracts");
    expect(await screen.findByText("Signing you in…")).toBeInTheDocument();
    expect(msal.startEntraSignIn).toHaveBeenCalledWith(config, "/contracts");
  });

  it("adopts the token, checks /me and lands on the target", async () => {
    msal.completeEntraSignIn.mockResolvedValue({
      accessToken: "entra-token",
      expiresInS: 3600,
      redirect: "/",
    });
    server.use(
      http.get("*/api/v1/identity/me", () =>
        HttpResponse.json(
          makeMe({ display_name: "Alice", idp: "entra", username: null }),
        ),
      ),
      http.get("*/api/v1/identity/me/capabilities", () =>
        HttpResponse.json({
          folder_id: null,
          roles: [],
          permissions: [],
          inheritance_blocked: false,
          grantable_roles: [],
        }),
      ),
      http.get("*/api/v1/identity/folders", () =>
        HttpResponse.json({ items: [], next_cursor: null }),
      ),
    );
    const { session } = mount("/auth/callback");
    expect(
      await screen.findByRole("heading", { level: 1, name: "Welcome, Alice" }),
    ).toBeInTheDocument();
    expect(session.idp()).toBe("entra");
  });

  it("shows the API's refusal on the failure card", async () => {
    msal.completeEntraSignIn.mockResolvedValue({
      accessToken: "entra-token",
      expiresInS: 3600,
      redirect: "/",
    });
    server.use(
      http.get("*/api/v1/identity/me", () =>
        HttpResponse.json(
          {
            type: "urn:dc:problem:principal-not-registered",
            title: "Principal not registered",
            status: 403,
            detail: "Ask an administrator to register you.",
          },
          {
            status: 403,
            headers: { "Content-Type": "application/problem+json" },
          },
        ),
      ),
    );
    mount("/auth/callback");
    expect(
      await screen.findByText("Principal not registered"),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Try loading again" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Back to sign in" }),
    ).toBeInTheDocument();
  });

  it("falls back to the fixed failure copy when MSAL rejects", async () => {
    msal.completeEntraSignIn.mockRejectedValue(new Error("access_denied"));
    mount("/auth/callback");
    expect(
      await screen.findByText("Microsoft sign-in did not complete"),
    ).toBeInTheDocument();
  });

  it("offers a way back when the callback is slow", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    msal.completeEntraSignIn.mockReturnValue(new Promise(() => undefined));
    mount("/auth/callback");
    expect(await screen.findByText("Signing you in…")).toBeInTheDocument();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_500);
    });
    expect(
      screen.getByText("This is taking longer than expected."),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Back to sign in" }),
    ).toBeInTheDocument();
  });
});

describe("the Entra callback failures and retries", () => {
  const failed = () => screen.findByText("Microsoft sign-in did not complete");

  it("fails at once without a request when Entra is off, and goes back to sign in", async () => {
    const user = userEvent.setup();
    // The sign-in page probes for a refresh cookie; there is none, so identity answers 401.
    server.use(
      http.post("*/api/v1/identity/auth/refresh", () =>
        HttpResponse.json(
          {
            type: "urn:dc:problem:invalid-credentials",
            title: "Unauthorized",
            status: 401,
            detail: "Invalid or expired refresh token.",
          },
          {
            status: 401,
            headers: { "Content-Type": "application/problem+json" },
          },
        ),
      ),
    );
    const { router } = mount("/auth/callback", { entraEnabled: false });
    expect(await failed()).toBeInTheDocument();
    expect(msal.completeEntraSignIn).not.toHaveBeenCalled();
    expect(msal.startEntraSignIn).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Back to sign in" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/signin");
    });
  });

  it("shows the failure card when the redirect cannot start, and again when the retry cannot", async () => {
    const user = userEvent.setup();
    msal.startEntraSignIn.mockRejectedValue(new Error("popup blocked"));
    mount("/auth/callback?start=1&redirect=%2Faudit");
    expect(await failed()).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try loading again" }));
    await waitFor(() => {
      expect(msal.startEntraSignIn).toHaveBeenCalledTimes(2);
    });
    expect(await failed()).toBeInTheDocument();
    expect(msal.startEntraSignIn).toHaveBeenLastCalledWith(config, "/audit");
    msal.startEntraSignIn.mockResolvedValue(undefined);
  });

  it("fails when there is no redirect response, and the retry starts a new sign-in", async () => {
    const user = userEvent.setup();
    msal.completeEntraSignIn.mockResolvedValue(null);
    mount("/auth/callback?redirect=%2Fcards");
    expect(await failed()).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try loading again" }));
    expect(await screen.findByText("Signing you in…")).toBeInTheDocument();
    expect(msal.startEntraSignIn).toHaveBeenCalledWith(config, "/cards");
  });

  it("starts the redirect once under StrictMode's double effects", async () => {
    mount("/auth/callback?start=1", { strict: true });
    expect(await screen.findByText("Signing you in…")).toBeInTheDocument();
    expect(msal.startEntraSignIn).toHaveBeenCalledTimes(1);
  });

  it("adopts the token even when /me answers without a body", async () => {
    msal.completeEntraSignIn.mockResolvedValue({
      accessToken: "entra-token",
      expiresInS: 3600,
      redirect: "/signin/rotate",
    });
    server.use(
      http.get(
        "*/api/v1/identity/me",
        () => new HttpResponse(null, { status: 204 }),
      ),
      // Where the sign-in lands, the shell lists the folders it can see: none here.
      http.get("*/api/v1/identity/folders", () =>
        HttpResponse.json({ items: [], next_cursor: null }),
      ),
    );
    const { session, router } = mount("/auth/callback");
    await waitFor(() => {
      expect(session.idp()).toBe("entra");
    });
    await waitFor(() => {
      expect(router.state.location.pathname).not.toBe("/auth/callback");
    });
  });
});

/** Every key and value of a Web Storage area as one string. */
function storageText(storage: Storage): string {
  const parts: string[] = [];
  for (let index = 0; index < storage.length; index += 1) {
    const key = storage.key(index);
    if (key !== null) parts.push(key, storage.getItem(key) ?? "");
  }
  return parts.join("\n");
}

describe("the Entra callback finishing a re-authentication for the Mail tab", () => {
  const STEP_UP = "*/api/v1/identity/settings/mail/step-up";
  const ID_TOKEN = "id-token-canary-4d2e";
  const GRANT = "grant-canary-9a71";
  const future = () => new Date(Date.now() + 600_000).toISOString();

  function markPending(at: number = Date.now()) {
    window.sessionStorage.setItem(MAIL_STEP_UP_PENDING_KEY, String(at));
  }

  function shellHandlers() {
    server.use(
      http.get("*/api/v1/identity/me", () =>
        HttpResponse.json(
          makeMe({ display_name: "Alice", idp: "entra", username: null }),
        ),
      ),
      http.get("*/api/v1/identity/me/capabilities", () =>
        HttpResponse.json({
          folder_id: null,
          roles: [],
          permissions: [],
          inheritance_blocked: false,
          grantable_roles: [],
        }),
      ),
      http.get("*/api/v1/identity/folders", () =>
        HttpResponse.json({ items: [], next_cursor: null }),
      ),
    );
  }

  function grantAnswer(seen: { auth: string | null; body: unknown }[] = []) {
    server.use(
      http.post(STEP_UP, async ({ request }) => {
        seen.push({
          auth: request.headers.get("authorization"),
          body: await request.json(),
        });
        return HttpResponse.json({ grant: GRANT, expires_at: future() });
      }),
    );
    return seen;
  }

  async function landed(router: { state: { location: { pathname: string } } }) {
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/admin/settings");
    });
  }

  it("posts only the ID token, keeps the grant in memory and leaves the session untouched", async () => {
    shellHandlers();
    const seen = grantAnswer();
    tokenStore.set("session-token-1", 900);
    markPending();
    msal.completeEntraStepUp.mockResolvedValue({
      idToken: ID_TOKEN,
      homeAccountId: "acc-1",
    });
    const { router, session } = mount("/auth/callback");
    await landed(router);
    expect(router.state.location.search).toEqual({ tab: "mail" });
    expect(seen).toEqual([
      { auth: "Bearer session-token-1", body: { id_token: ID_TOKEN } },
    ]);
    expect(mailStepUpGrant()).toBe(GRANT);
    expect(mailStepUpState()).toEqual({ held: true, failure: null });
    // The session is the one it was: same token, no sign-in adopted.
    expect(tokenStore.get()?.token).toBe("session-token-1");
    expect(msal.completeEntraSignIn).not.toHaveBeenCalled();
    expect(session.idp()).toBeNull();
    // The marker is gone and neither secret reached storage, the URL or the page.
    expect(window.sessionStorage.getItem(MAIL_STEP_UP_PENDING_KEY)).toBeNull();
    for (const text of [ID_TOKEN, GRANT]) {
      expect(storageText(window.sessionStorage)).not.toContain(text);
      expect(storageText(window.localStorage)).not.toContain(text);
      expect(window.location.href).not.toContain(text);
      expect(router.state.location.href).not.toContain(text);
      expect(document.body.innerHTML).not.toContain(text);
    }
  });

  it("renews the signed-in session the usual way after a reload, then asks for the grant", async () => {
    shellHandlers();
    const seen = grantAnswer();
    server.use(
      http.post("*/api/v1/identity/auth/refresh", () =>
        HttpResponse.json({
          access_token: "restored-token",
          expires_in: 900,
          scope: "",
          token_type: "Bearer",
        }),
      ),
    );
    markPending();
    msal.completeEntraStepUp.mockResolvedValue({
      idToken: ID_TOKEN,
      homeAccountId: "acc-1",
    });
    const { router } = mount("/auth/callback");
    await landed(router);
    expect(seen[0]?.auth).toBe("Bearer restored-token");
    expect(mailStepUpGrant()).toBe(GRANT);
  });

  function grantOnce(seen: string[] = []) {
    // The ID token is single-use: identity refuses it the second time.
    server.use(
      http.post(STEP_UP, async ({ request }) => {
        seen.push(JSON.stringify(await request.json()));
        return seen.length === 1
          ? HttpResponse.json({ grant: GRANT, expires_at: future() })
          : HttpResponse.json(
              { type: "urn:dc:problem:unauthenticated", status: 401 },
              { status: 401 },
            );
      }),
    );
    return seen;
  }

  it("leaves no callback entry behind: Back skips it and the grant stays", async () => {
    shellHandlers();
    const seen = grantOnce();
    tokenStore.set("session-token-1", 900);
    markPending();
    msal.completeEntraStepUp.mockResolvedValue({
      idToken: ID_TOKEN,
      homeAccountId: "acc-1",
    });
    const { router } = mount("/auth/callback", { before: ["/"] });
    await landed(router);
    act(() => {
      router.history.back();
    });
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/");
    });
    expect(seen).toHaveLength(1);
    expect(mailStepUpGrant()).toBe(GRANT);
    expect(mailStepUpState()).toEqual({ held: true, failure: null });
  });

  it("never sends the ID token again when the callback mounts a second time", async () => {
    shellHandlers();
    const seen = grantOnce();
    tokenStore.set("session-token-1", 900);
    markPending();
    msal.completeEntraStepUp.mockResolvedValue({
      idToken: ID_TOKEN,
      homeAccountId: "acc-1",
    });
    const { router } = mount("/auth/callback");
    await landed(router);
    act(() => {
      router.history.push("/auth/callback");
    });
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/admin/settings");
    });
    expect(seen).toHaveLength(1);
    expect(mailStepUpGrant()).toBe(GRANT);
    expect(mailStepUpState()).toEqual({ held: true, failure: null });
  });

  it("finishes once under StrictMode's double effects", async () => {
    shellHandlers();
    const seen = grantAnswer();
    tokenStore.set("session-token-1", 900);
    markPending();
    msal.completeEntraStepUp.mockResolvedValue({
      idToken: ID_TOKEN,
      homeAccountId: "acc-1",
    });
    const { router } = mount("/auth/callback", { strict: true });
    await landed(router);
    expect(seen).toHaveLength(1);
    expect(msal.completeEntraStepUp).toHaveBeenCalledTimes(1);
  });

  it("opens the tab locked with a failure when Microsoft refused or the account differs", async () => {
    shellHandlers();
    const seen = grantAnswer();
    tokenStore.set("session-token-1", 900);
    markPending();
    msal.completeEntraStepUp.mockRejectedValue(new Error("access_denied"));
    const { router } = mount("/auth/callback");
    await landed(router);
    expect(seen).toEqual([]);
    expect(mailStepUpState()).toEqual({
      held: false,
      failure: "return-failed",
    });
    expect(mailStepUpGrant()).toBeNull();
    expect(tokenStore.get()?.token).toBe("session-token-1");
  });

  it("opens the tab locked when no response was pending", async () => {
    shellHandlers();
    const seen = grantAnswer();
    tokenStore.set("session-token-1", 900);
    markPending();
    msal.completeEntraStepUp.mockResolvedValue(null);
    const { router } = mount("/auth/callback");
    await landed(router);
    expect(seen).toEqual([]);
    expect(mailStepUpState().failure).toBe("return-failed");
  });

  it.each([
    ["step-up-invalid", "return-failed"],
    ["step-up-unavailable", "unavailable"],
    ["too-many-attempts", "return-failed"],
  ])("maps a refusal %s of identity to %s", async (slug, failure) => {
    shellHandlers();
    server.use(
      http.post(STEP_UP, () =>
        HttpResponse.json(
          { type: `urn:dc:problem:${slug}`, title: "Refused", status: 403 },
          {
            status: 403,
            headers: { "Content-Type": "application/problem+json" },
          },
        ),
      ),
    );
    tokenStore.set("session-token-1", 900);
    markPending();
    msal.completeEntraStepUp.mockResolvedValue({
      idToken: ID_TOKEN,
      homeAccountId: "acc-1",
    });
    const { router } = mount("/auth/callback");
    await landed(router);
    expect(mailStepUpState()).toEqual({ held: false, failure });
    expect(tokenStore.get()?.token).toBe("session-token-1");
  });

  it("ignores and clears a marker older than ten minutes: a normal sign-in follows", async () => {
    shellHandlers();
    markPending(Date.now() - 11 * 60 * 1000);
    msal.completeEntraSignIn.mockResolvedValue(null);
    mount("/auth/callback");
    expect(
      await screen.findByText("Microsoft sign-in did not complete"),
    ).toBeInTheDocument();
    expect(msal.completeEntraStepUp).not.toHaveBeenCalled();
    expect(msal.completeEntraSignIn).toHaveBeenCalledTimes(1);
    expect(window.sessionStorage.getItem(MAIL_STEP_UP_PENDING_KEY)).toBeNull();
  });

  it("drops a leftover marker when an ordinary sign-in starts", async () => {
    markPending();
    mount("/auth/callback?start=1");
    expect(await screen.findByText("Signing you in…")).toBeInTheDocument();
    expect(window.sessionStorage.getItem(MAIL_STEP_UP_PENDING_KEY)).toBeNull();
    expect(msal.completeEntraStepUp).not.toHaveBeenCalled();
  });
});
