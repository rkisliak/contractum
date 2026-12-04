// The volume-teardown project: runs after `volume` and `volume-dark` (the teardown of
// `volume-setup`) and revokes the admin's seeded `vol-pat-*` tokens. The seed holds 110 of them
// under a raised token limit; the settings spec resets that limit, and an admin left above it gets
// 409 on every new token in the other suites. The next volume run seeds them again.
import { request } from "@playwright/test";
import { expect, test } from "./fixtures";
import { adminPassword } from "./journey-helpers";
import { Client } from "./seed-client";

const GATEWAY_URL = process.env.DC_UI_E2E_SETUP_URL ?? "https://traefik";

test("revoke the admin's volume tokens", async () => {
  test.setTimeout(10 * 60_000);
  const ctx = await request.newContext({
    baseURL: GATEWAY_URL,
    ignoreHTTPSErrors: true,
  });
  try {
    const login = await ctx.post("/api/v1/identity/auth/login", {
      data: { username: "admin", password: adminPassword() },
    });
    expect(login.ok(), "admin sign-in").toBe(true);
    const { access_token } = (await login.json()) as { access_token: string };
    const api = new Client(ctx, access_token, "volume teardown");
    const seeded = async () =>
      (
        await api.all<{ id: string; name: string; status: string }>(
          "identity/pats",
        )
      ).filter((t) => t.status === "active" && t.name.startsWith("vol-pat-"));
    for (const pat of await seeded())
      await api.call("DELETE", `identity/pats/${pat.id}`);
    expect(await seeded(), "active vol-pat tokens left").toEqual([]);
  } finally {
    await ctx.dispose();
  }
});
