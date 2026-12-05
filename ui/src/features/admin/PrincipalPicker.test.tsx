// The principal picker on its own: what it says when the caller may not list users, and when a
// list is longer than the picker loads.
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { renderWithApi } from "@/test/governance-hooks";
import { http, HttpResponse, server } from "@/test/msw";
import { makeMe } from "@/test/renderApp";
import { PrincipalPicker } from "./PrincipalPicker";

const TRUNCATED = /Only the first 5000 .+ could be loaded\./;

function serve() {
  server.use(
    http.get("*/api/v1/identity/me", () =>
      HttpResponse.json(makeMe({ global_permissions: [] })),
    ),
    // A list that never ends: the picker stops at its page limit.
    http.get("*/api/v1/identity/groups", ({ request }) => {
      const page = Number(new URL(request.url).searchParams.get("cursor") ?? 0);
      return HttpResponse.json({
        items: page === 0 ? [{ id: "g-1", name: "data-eng" }] : [],
        next_cursor: String(page + 1),
      });
    }),
  );
}

describe("PrincipalPicker without the right to list users", () => {
  it("says in the compact popup that users are not available", async () => {
    serve();
    const user = userEvent.setup();
    renderWithApi(
      <PrincipalPicker
        types={["user"]}
        compact={{ label: "Owner" }}
        value={null}
        onChange={() => {}}
      />,
    );
    await user.type(
      await screen.findByRole("combobox", { name: "Owner" }),
      "ada",
    );
    expect(await screen.findByText(/not available/i)).toBeInTheDocument();
  });

  it("says under the full search that users are not available", async () => {
    serve();
    const user = userEvent.setup();
    renderWithApi(
      <PrincipalPicker types={["user"]} value={null} onChange={() => {}} />,
    );
    await user.type(await screen.findByRole("combobox"), "ada");
    expect(await screen.findByText(/not available/i)).toBeInTheDocument();
  });
});

describe("PrincipalPicker with a list longer than it loads", () => {
  it("says so under the full search", async () => {
    serve();
    const user = userEvent.setup();
    renderWithApi(
      <PrincipalPicker
        types={["local_group"]}
        value={null}
        onChange={() => {}}
      />,
    );
    await user.type(await screen.findByRole("combobox"), "data");
    expect(await screen.findByText(TRUNCATED)).toBeInTheDocument();
  });

  it("says so in the compact popup", async () => {
    serve();
    const user = userEvent.setup();
    renderWithApi(
      <PrincipalPicker
        types={["local_group"]}
        compact={{ label: "Owner" }}
        value={null}
        onChange={() => {}}
      />,
    );
    await user.type(
      await screen.findByRole("combobox", { name: "Owner" }),
      "data",
    );
    expect(await screen.findByText(TRUNCATED)).toBeInTheDocument();
  });
});
