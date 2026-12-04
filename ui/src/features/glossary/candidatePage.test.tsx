// The candidate evidence page through the real router: the header and facts, the evidence table
// (contract rows link to the contract's Latest version, upload rows show the table), the one
// NotFound for a hidden or unknown candidate, and names and descriptions as plain text.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { GlossaryCandidate } from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import { http, HttpResponse } from "@/test/msw";
import { makeFolder, renderApp, rootFolder } from "@/test/renderApp";
import { evidenceType } from "./CandidatePage";

vi.setConfig({ testTimeout: 60000 });

afterEach(() => {
  tokenStore.clear();
});

const acme = makeFolder({
  id: "acme-id",
  slug: "acme",
  display_name: "Acme",
  path: "acme",
});
const folders = [rootFolder, acme];
const CURATOR = [
  "folder:read",
  "glossary:read-approved",
  "glossary:read",
  "glossary:curate",
];

const LONG = "A customer is a party that ".repeat(40);

const contractEvidence: GlossaryCandidate["evidence"][number] = {
  source: "contract",
  folder_id: "acme-id",
  contract_id: "k-1",
  version_id: "v-1",
  pointer: "/schema/0/properties/0",
  table_name: null,
  column_name: "customer_id",
  logical_type: "string",
  physical_type: "varchar(36)",
  description: LONG,
};

function candidate(
  overrides: Partial<GlossaryCandidate> = {},
): GlossaryCandidate {
  return {
    id: "c-1",
    label: "customer_id",
    logical_type: "string",
    partition_folder_id: "acme-id",
    sample_keys: ["customer id", "cust id"],
    state: "open",
    can_act: true,
    meaning: null,
    merged_into_id: null,
    term_id: null,
    evidence: [
      contractEvidence,
      {
        source: "upload",
        folder_id: "acme-id",
        contract_id: null,
        version_id: null,
        pointer: null,
        table_name: "crm.accounts",
        column_name: "cust_id",
        logical_type: null,
        physical_type: "text",
        description: null,
      },
    ],
    ...overrides,
  };
}

function renderCandidate(answer: GlossaryCandidate | 404) {
  return renderApp("/glossary/candidates/c-1", {
    folders,
    permissions: CURATOR,
    handlers: [
      http.get("*/api/v1/glossary/review-queue/summary", () =>
        HttpResponse.json({ pending: 0 }),
      ),
      http.get("*/api/v1/glossary/similar", () =>
        HttpResponse.json({ items: [] }),
      ),
      http.get("*/api/v1/glossary/candidates", () =>
        HttpResponse.json({ items: [], next_cursor: null }),
      ),
      http.get("*/api/v1/glossary/candidates/:candidateId", () =>
        answer === 404
          ? HttpResponse.json(
              {
                type: "urn:dc:problem:not-found",
                title: "Not found",
                status: 404,
                detail: "The resource does not exist.",
              },
              {
                status: 404,
                headers: { "content-type": "application/problem+json" },
              },
            )
          : HttpResponse.json(answer),
      ),
    ],
  });
}

describe("Candidate evidence page", () => {
  it("shows the label, state, inferred type and keys", async () => {
    renderCandidate(candidate());
    expect(
      await screen.findByRole("heading", { level: 1, name: "customer_id" }),
    ).toBeInTheDocument();
    expect(screen.getAllByText("Open").length).toBeGreaterThan(0);
    const facts = screen.getByRole("region", { name: "About this candidate" });
    expect(within(facts).getByText("string")).toBeInTheDocument();
    expect(within(facts).getByText("cust id")).toBeInTheDocument();
    expect(facts).toHaveTextContent("acme");
  });

  it("lists contract and upload evidence with a link to the contract", async () => {
    renderCandidate(candidate());
    const table = await screen.findByRole("table", {
      name: "Columns behind this candidate",
    });
    const link = within(table).getByRole("link", {
      name: "Open contract for column customer_id",
    });
    expect(link).toHaveAttribute("href", "/contracts/k-1/versions/latest");
    expect(within(table).getByText("string (varchar(36))")).toBeInTheDocument();
    expect(within(table).getByText("Table crm.accounts")).toBeInTheDocument();
    expect(within(table).getByText("text")).toBeInTheDocument();
    expect(
      within(table).getByText(LONG.trim(), { exact: false }),
    ).toBeInTheDocument();
  });

  it("renders the one NotFound page for a hidden or unknown candidate", async () => {
    renderCandidate(404);
    expect(
      await screen.findByText(
        "This item does not exist, or you do not have access to it.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(/forbidden|hidden/i)).toBeNull();
  });

  it("renders names and descriptions holding markup as literal text", async () => {
    const markup = '<img src=x onerror="alert(1)">';
    renderCandidate(
      candidate({
        label: markup,
        evidence: [
          {
            ...contractEvidence,
            column_name: `<b>${markup}</b>`,
            description: `**bold** ${markup}`,
          },
        ],
      }),
    );
    expect(
      await screen.findByRole("heading", { level: 1, name: markup }),
    ).toBeInTheDocument();
    expect(screen.getByText(`<b>${markup}</b>`)).toBeInTheDocument();
    expect(screen.getByText(`**bold** ${markup}`)).toBeInTheDocument();
    expect(document.querySelector("img[src='x']")).toBeNull();
    expect(document.querySelector("main b, main strong")).toBeNull();
  });
});

describe("evidenceType", () => {
  it("joins the logical and physical types, or names the one there is", () => {
    const row = contractEvidence;
    expect(evidenceType(row)).toBe("string (varchar(36))");
    expect(evidenceType({ ...row, physical_type: null })).toBe("string");
    expect(evidenceType({ ...row, logical_type: null })).toBe("varchar(36)");
    expect(
      evidenceType({ ...row, logical_type: null, physical_type: null }),
    ).toBe("Not set");
  });
});

describe("Candidate page states", () => {
  it.each([
    {
      state: "merged" as const,
      extra: { merged_into_id: "c-2" },
      note: "This candidate was merged into another candidate.",
      link: [
        "Open the candidate it was merged into",
        "/glossary/candidates/c-2",
      ],
    },
    {
      state: "dismissed" as const,
      extra: {},
      note: /dismissed/i,
      link: null,
    },
  ])("explains a $state candidate", async ({ state, extra, note, link }) => {
    renderCandidate(candidate({ state, ...extra }));
    await screen.findByRole("heading", { level: 1, name: "customer_id" });
    expect(
      screen.getByText(note, { selector: "p", exact: false }),
    ).toBeVisible();
    expect(screen.queryByRole("group", { name: /action/i })).toBeNull();
    if (link)
      expect(screen.getByRole("link", { name: link[0] })).toHaveAttribute(
        "href",
        link[1],
      );
  });

  it("names a source it cannot link, and says when there is no type or key", async () => {
    renderCandidate(
      candidate({
        logical_type: null,
        sample_keys: [],
        evidence: [
          { ...contractEvidence, contract_id: null, column_name: "a" },
          {
            ...contractEvidence,
            source: "upload",
            contract_id: null,
            table_name: null,
            column_name: "b",
          },
        ],
      }),
    );
    const table = await screen.findByRole("table", {
      name: "Columns behind this candidate",
    });
    expect(within(table).getByRole("cell", { name: "Contract" })).toBeVisible();
    expect(within(table).getByRole("cell", { name: "Upload" })).toBeVisible();
    expect(within(table).queryByRole("link")).toBeNull();
    const facts = screen.getByRole("region", { name: "About this candidate" });
    expect(within(facts).getByText("Not set")).toBeVisible();
    expect(within(facts).queryByText("cust id")).toBeNull();
  });

  it("says that no column is left to show", async () => {
    renderCandidate(candidate({ evidence: [] }));
    await screen.findByRole("heading", { level: 1, name: "customer_id" });
    expect(
      screen.queryByRole("table", { name: "Columns behind this candidate" }),
    ).toBeNull();
    expect(
      screen.getByText("No evidence you can read is left for this candidate."),
    ).toBeVisible();
  });

  it("offers a retry for a failure that is not a missing candidate", async () => {
    let asked = 0;
    renderApp("/glossary/candidates/c-1", {
      folders,
      permissions: CURATOR,
      handlers: [
        http.get("*/api/v1/glossary/candidates/:candidateId", () => {
          asked += 1;
          return asked === 1
            ? HttpResponse.json(
                { type: "about:blank", title: "Unavailable", status: 503 },
                {
                  status: 503,
                  headers: { "content-type": "application/problem+json" },
                },
              )
            : HttpResponse.json(candidate());
        }),
      ],
    });
    await userEvent.click(
      await screen.findByRole("button", { name: "Retry loading" }),
    );
    expect(
      await screen.findByRole("heading", { level: 1, name: "customer_id" }),
    ).toBeVisible();
    expect(asked).toBe(2);
  });

  it.each(["Promote…", "Merge into…", "Dismiss"])(
    "closes the %s dialog with Escape and writes nothing",
    async (name) => {
      renderCandidate(candidate());
      await screen.findByRole("heading", { level: 1, name: "customer_id" });
      await userEvent.click(screen.getByRole("button", { name }));
      await screen.findByRole("dialog");
      await userEvent.keyboard("{Escape}");
      await waitFor(() => {
        expect(screen.queryByRole("dialog")).toBeNull();
      });
      expect(screen.getByRole("button", { name })).toBeEnabled();
    },
  );
});
