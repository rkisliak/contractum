// Meaning chips on the version page: "<term> v<version>" with the state badge linking to the
// term, a neutral "Meaning not available" chip with no link, nothing for a version without
// bindings; and the Glossary updates notice only for contract editors.
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { RequestHandler } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";
import { tokenStore } from "@/auth/tokenStore";
import {
  CONTRACT_ALL,
  CONTRACT_API,
  CONTRACT_READER,
  contractFolders,
  contractHandlers,
  makeVersion,
} from "@/test/contracts-fixtures";
import {
  glossaryUpdateFixture,
  meaningFixture,
} from "@/test/glossary-fixtures";
import { http, HttpResponse } from "@/test/msw";
import { renderApp } from "@/test/renderApp";

vi.setConfig({ testTimeout: 60000 });

afterEach(() => {
  tokenStore.clear();
});

function renderVersion(permissions: string[], handlers: RequestHandler[] = []) {
  return renderApp("/contracts/c-1/versions/1.0.0", {
    folders: contractFolders,
    permissions,
    handlers: [
      ...handlers,
      http.get(`${CONTRACT_API}/versions/1.0.0/metadata`, () =>
        HttpResponse.json(makeVersion("1.0.0", { status: "latest" })),
      ),
      http.get(
        `${CONTRACT_API}/versions/1.0.0`,
        () =>
          new HttpResponse("apiVersion: v3.1.0\n", {
            headers: { "Content-Type": "application/yaml" },
          }),
      ),
      ...contractHandlers(),
    ],
  });
}

const meanings = (bindings: unknown[]) =>
  http.get(`${CONTRACT_API}/versions/:ref/meanings`, () =>
    HttpResponse.json({
      contract_id: "c-1",
      version_id: "v-1.0.0",
      semver: "1.0.0",
      bindings,
    }),
  );

describe("meaning chips", () => {
  it("links a bound column's term and marks an unavailable one", async () => {
    renderVersion(CONTRACT_READER, [
      meanings([
        meaningFixture(),
        meaningFixture({
          binding_pointer: "/schema/0/properties/1/authoritativeDefinitions/0",
          column: "secret_code",
          available: false,
          name: null,
          version: null,
          term_id: "term-2",
        }),
      ]),
    ]);
    const section = await screen.findByRole("region", { name: "Meaning" });
    const link = within(section).getByRole("link", {
      name: "Customer ID v1.0",
    });
    expect(link).toHaveAttribute("href", "/glossary/terms/term-1");
    expect(within(section).getByText("Approved")).toBeInTheDocument();
    expect(within(section).getByText("secret_code")).toBeInTheDocument();
    expect(
      within(section).getByText("Meaning not available"),
    ).toBeInTheDocument();
    expect(within(section).getAllByRole("link")).toHaveLength(1);
  });

  it("renders nothing for a version without bindings", async () => {
    renderVersion(CONTRACT_READER);
    expect(
      await screen.findByRole("region", { name: "Version 1.0.0" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Meaning" })).toBeNull();
  });
});

describe("glossary updates notice", () => {
  it("lists moved-on terms for an editor", async () => {
    renderVersion(CONTRACT_ALL, [
      http.get(`${CONTRACT_API}/glossary-updates`, () =>
        HttpResponse.json({
          contract_id: "c-1",
          updates: [
            glossaryUpdateFixture(),
            glossaryUpdateFixture({
              term_id: "term-3",
              name: null,
              state: "deprecated",
              current_major: null,
            }),
          ],
        }),
      ),
    ]);
    expect(await screen.findByText("Glossary updates")).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Customer ID: bound to v1, now v2" }),
    ).toHaveAttribute("href", "/glossary/terms/term-1");
    expect(
      screen.getByText("A term you cannot see: bound to v1, deprecated"),
    ).toBeInTheDocument();
  });

  it("asks nothing and shows nothing without contract:update", async () => {
    let asked = false;
    renderVersion(CONTRACT_READER, [
      http.get(`${CONTRACT_API}/glossary-updates`, () => {
        asked = true;
        return HttpResponse.json({ contract_id: "c-1", updates: [] });
      }),
    ]);
    expect(
      await screen.findByRole("region", { name: "Version 1.0.0" }),
    ).toBeInTheDocument();
    expect(screen.queryByText("Glossary updates")).toBeNull();
    expect(asked).toBe(false);
  });
});

describe("meaning chips failures", () => {
  it("offers a retry and then shows the chips, naming an unnamed column by its pointer", async () => {
    let asked = 0;
    renderVersion(CONTRACT_READER, [
      http.get(`${CONTRACT_API}/versions/:ref/meanings`, () => {
        asked += 1;
        return asked === 1
          ? HttpResponse.json(
              { type: "about:blank", title: "Unavailable", status: 503 },
              {
                status: 503,
                headers: { "content-type": "application/problem+json" },
              },
            )
          : HttpResponse.json({
              contract_id: "c-1",
              version_id: "v-1.0.0",
              semver: "1.0.0",
              bindings: [
                meaningFixture({
                  column: null,
                  pointer: "/schema/0/properties/7",
                }),
              ],
            });
      }),
    ]);
    await userEvent.click(
      await screen.findByRole("button", { name: "Retry loading" }),
    );
    const section = await screen.findByRole("region", { name: "Meaning" });
    expect(within(section).getByText("/schema/0/properties/7")).toBeVisible();
  });
});
