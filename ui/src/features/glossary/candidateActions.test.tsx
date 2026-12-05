// The steward's decisions on the candidate page through the real router: Fix meaning (PATCH with
// every part, the saved values), Merge into (a search of the other open candidates of the same
// Organization, landing on the target), Dismiss (a required reason, back to the queue), the
// controls disabled with one reason without can_act, hidden on a closed candidate, and refusals
// (409 candidate-closed, 422 candidate-merge-refused) through ProblemAlert.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { GlossaryCandidate, GlossaryCandidateItem } from "@/api/types";
import { tokenStore } from "@/auth/tokenStore";
import { http, HttpResponse } from "@/test/msw";
import { makeFolder, renderApp, rootFolder } from "@/test/renderApp";
import { meaningBody } from "./CandidateMeaningForm";
import { glossaryCopy } from "./copy";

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

function candidate(
  overrides: Partial<GlossaryCandidate> = {},
): GlossaryCandidate {
  return {
    id: "c-1",
    label: "customer_id",
    logical_type: "string",
    partition_folder_id: "acme-id",
    sample_keys: ["customer id"],
    state: "open",
    can_act: true,
    meaning: null,
    merged_into_id: null,
    term_id: null,
    evidence: [],
    ...overrides,
  };
}

function item(
  overrides: Partial<GlossaryCandidateItem>,
): GlossaryCandidateItem {
  return {
    id: "c-2",
    label: "cust_id",
    logical_type: "string",
    partition_folder_id: "acme-id",
    sample_keys: ["cust id"],
    state: "open",
    ...overrides,
  };
}

function problem(status: number, slug: string, detail: string) {
  return HttpResponse.json(
    { type: `urn:dc:problem:${slug}`, title: "Refused", status, detail },
    { status, headers: { "content-type": "application/problem+json" } },
  );
}

type Calls = { patch: unknown[]; merge: unknown[]; dismiss: unknown[] };

function renderPage(
  start: GlossaryCandidate,
  {
    patch,
    merge,
    dismiss,
  }: {
    patch?: (body: unknown) => Response;
    merge?: (body: unknown) => Response;
    dismiss?: (body: unknown) => Response;
  } = {},
) {
  let current = start;
  const calls: Calls = { patch: [], merge: [], dismiss: [] };
  const target = candidate({ id: "c-2", label: "cust_id" });
  const view = renderApp("/glossary/candidates/c-1", {
    folders,
    permissions: CURATOR,
    handlers: [
      http.get("*/api/v1/glossary/review-queue/summary", () =>
        HttpResponse.json({ pending: 0 }),
      ),
      http.get("*/api/v1/glossary/candidates", ({ request }) => {
        // Like the server: one Organization's candidates when the folder is asked for.
        const partition = new URL(request.url).searchParams.get(
          "partition_folder_id",
        );
        return HttpResponse.json({
          items: [
            item({ id: "c-1", label: "customer_id" }),
            item({}),
            item({ id: "c-3", label: "cuid", logical_type: null }),
            item({
              id: "c-9",
              label: "client_id",
              partition_folder_id: "other",
            }),
          ].filter(
            (row) =>
              partition === null || row.partition_folder_id === partition,
          ),
          next_cursor: null,
        });
      }),
      http.get("*/api/v1/glossary/candidates/:candidateId", ({ params }) =>
        HttpResponse.json(params.candidateId === "c-2" ? target : current),
      ),
      http.patch(
        "*/api/v1/glossary/candidates/:candidateId",
        async ({ request }) => {
          const body = await request.json();
          calls.patch.push(body);
          if (patch) return patch(body);
          current = {
            ...current,
            meaning: body as GlossaryCandidate["meaning"],
          };
          return HttpResponse.json(current);
        },
      ),
      http.post(
        "*/api/v1/glossary/candidates/:candidateId/merge",
        async ({ request }) => {
          const body = await request.json();
          calls.merge.push(body);
          return merge ? merge(body) : HttpResponse.json(target);
        },
      ),
      http.post(
        "*/api/v1/glossary/candidates/:candidateId/dismiss",
        async ({ request }) => {
          const body = await request.json();
          calls.dismiss.push(body);
          if (dismiss) return dismiss(body);
          current = { ...current, state: "dismissed" };
          return HttpResponse.json(current);
        },
      ),
    ],
  });
  return { ...view, calls };
}

async function heading() {
  return screen.findByRole("heading", { level: 1, name: "customer_id" });
}

describe("meaningBody", () => {
  it("trims the parts and clears the empty ones", () => {
    expect(
      meaningBody({ name: "  Customer ID ", definition: " ", logicalType: "" }),
    ).toEqual({ name: "Customer ID", definition: null, logical_type: null });
    expect(
      meaningBody({ name: "", definition: "A party", logicalType: "string" }),
    ).toEqual({ name: null, definition: "A party", logical_type: "string" });
  });
});

describe("Candidate actions", () => {
  it("fixes the meaning and shows the saved values", async () => {
    const { calls } = renderPage(candidate());
    await heading();
    const card = screen.getByRole("region", { name: "Meaning" });
    expect(within(card).getAllByText("Not set")).toHaveLength(3);
    await userEvent.click(
      within(card).getByRole("button", { name: "Fix meaning" }),
    );
    await userEvent.type(within(card).getByLabelText(/^Name/), "Customer ID");
    await userEvent.type(
      within(card).getByLabelText(/^Definition/),
      "The party that buys.",
    );
    await userEvent.selectOptions(
      within(card).getByRole("combobox", { name: /Logical type/ }),
      "string",
    );
    await userEvent.click(
      within(card).getByRole("button", { name: "Save meaning" }),
    );
    expect(await screen.findByText("Meaning saved")).toBeVisible();
    expect(calls.patch).toEqual([
      {
        name: "Customer ID",
        definition: "The party that buys.",
        logical_type: "string",
      },
    ]);
    await waitFor(() => {
      expect(within(card).getByText("The party that buys.")).toBeVisible();
    });
    expect(within(card).getByText("Customer ID")).toBeVisible();
  });

  it("shows candidate-closed through ProblemAlert", async () => {
    renderPage(candidate(), {
      patch: () =>
        problem(409, "candidate-closed", "The candidate was already decided."),
    });
    await heading();
    const card = screen.getByRole("region", { name: "Meaning" });
    await userEvent.click(
      within(card).getByRole("button", { name: "Fix meaning" }),
    );
    await userEvent.type(within(card).getByLabelText(/^Name/), "Customer ID");
    await userEvent.click(
      within(card).getByRole("button", { name: "Save meaning" }),
    );
    expect(
      await screen.findByText("The candidate was already decided."),
    ).toBeVisible();
  });

  it("merges into another open candidate of the same Organization", async () => {
    const { calls } = renderPage(candidate());
    await heading();
    await userEvent.click(screen.getByRole("button", { name: "Merge into…" }));
    const dialog = await screen.findByRole("dialog", {
      name: "Merge customer_id into another candidate",
    });
    const search = within(dialog).getByRole("combobox", {
      name: "Search open candidates",
    });
    await userEvent.type(search, "cu");
    const option = await screen.findByRole("option", { name: /cust_id/ });
    // The candidate itself and other Organizations' candidates are left out.
    expect(screen.queryByRole("option", { name: /customer_id/ })).toBeNull();
    expect(screen.queryByRole("option", { name: /client_id/ })).toBeNull();
    await userEvent.click(option);
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Merge" }),
    );
    expect(
      await screen.findByRole("heading", { level: 1, name: "cust_id" }),
    ).toBeVisible();
    expect(calls.merge).toEqual([{ into_candidate_id: "c-2" }]);
  });

  it("asks for a merge target and shows candidate-merge-refused", async () => {
    renderPage(candidate(), {
      merge: () =>
        problem(422, "candidate-merge-refused", "This merge is not possible."),
    });
    await heading();
    await userEvent.click(screen.getByRole("button", { name: "Merge into…" }));
    const dialog = await screen.findByRole("dialog", {
      name: "Merge customer_id into another candidate",
    });
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Merge" }),
    );
    expect(
      within(dialog).getByText("Choose the candidate to merge into."),
    ).toBeVisible();
    await userEvent.type(
      within(dialog).getByRole("combobox", { name: "Search open candidates" }),
      "cu",
    );
    await userEvent.click(
      await screen.findByRole("option", { name: /cust_id/ }),
    );
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Merge" }),
    );
    expect(
      await within(dialog).findByText("This merge is not possible."),
    ).toBeVisible();
  });

  it("dismisses with a required reason and returns to the queue", async () => {
    const { calls } = renderPage(candidate());
    await heading();
    await userEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    const dialog = await screen.findByRole("dialog", {
      name: "Dismiss customer_id?",
    });
    expect(dialog).toHaveTextContent("stays dismissed");
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Dismiss candidate" }),
    );
    expect(
      within(dialog).getByText("Give a reason for dismissing the candidate."),
    ).toBeVisible();
    expect(calls.dismiss).toEqual([]);
    await userEvent.type(
      within(dialog).getByLabelText(/^Reason/),
      "A technical key, not a business term.",
    );
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Dismiss candidate" }),
    );
    expect(await screen.findByText("customer_id dismissed")).toBeVisible();
    expect(
      await screen.findByRole("heading", { level: 1, name: "Candidate terms" }),
    ).toBeVisible();
    expect(calls.dismiss).toEqual([
      { reason: "A technical key, not a business term." },
    ]);
  });

  it("disables the controls with one reason without can_act", async () => {
    renderPage(candidate({ can_act: false }));
    await heading();
    const reason = screen.getByText(
      "Only stewards of this Organization can act on this candidate.",
    );
    for (const name of ["Merge into…", "Dismiss", "Fix meaning"]) {
      const button = screen.getByRole("button", { name });
      expect(button).toBeDisabled();
      expect(button).toHaveAccessibleDescription(reason.textContent);
    }
  });

  it("hides the controls on a closed candidate and links the promoted term", async () => {
    renderPage(candidate({ state: "promoted", term_id: "t-1" }));
    await heading();
    expect(
      screen.getByText("This candidate was promoted to a proposed term."),
    ).toBeVisible();
    expect(
      screen.getByRole("link", { name: "Open the proposed term" }),
    ).toHaveAttribute("href", "/glossary/terms/t-1");
    for (const name of ["Merge into…", "Dismiss", "Fix meaning"])
      expect(screen.queryByRole("button", { name })).toBeNull();
  });
});

/** A response the test releases when it has looked at the pending state. */
function gate() {
  let release: () => void = () => undefined;
  const wait = new Promise<void>((resolve) => {
    release = resolve;
  });
  return { wait, release };
}

function held(answer: () => Response) {
  const { wait, release } = gate();
  return {
    release,
    handler: () => wait.then(answer) as unknown as Response,
  };
}

async function openDialog(button: string) {
  await heading();
  await userEvent.click(screen.getByRole("button", { name: button }));
  return screen.findByRole("dialog");
}

describe("Dismiss dialog", () => {
  it("cannot be closed while the dismissal runs", async () => {
    const pending = held(() =>
      HttpResponse.json(candidate({ state: "dismissed" })),
    );
    renderPage(candidate(), { dismiss: pending.handler });
    const dialog = await openDialog("Dismiss");
    await userEvent.type(within(dialog).getByLabelText(/^Reason/), "Noise");
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Dismiss candidate" }),
    );
    await waitFor(() => {
      expect(
        within(dialog).getByRole("button", { name: "Keep candidate" }),
      ).toBeDisabled();
    });
    await userEvent.keyboard("{Escape}");
    expect(screen.getByRole("dialog")).toBeVisible();
    pending.release();
    expect(await screen.findByText("customer_id dismissed")).toBeVisible();
  });

  it("puts a refused reason on its field, and starts empty when opened again", async () => {
    renderPage(candidate(), {
      dismiss: () =>
        HttpResponse.json(
          {
            type: "urn:dc:problem:validation-error",
            title: "Unprocessable Content",
            status: 422,
            errors: [{ pointer: "/body/reason", detail: "Too vague." }],
          },
          {
            status: 422,
            headers: { "content-type": "application/problem+json" },
          },
        ),
    });
    let dialog = await openDialog("Dismiss");
    await userEvent.type(within(dialog).getByLabelText(/^Reason/), "x");
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Dismiss candidate" }),
    );
    expect(await within(dialog).findByText("Too vague.")).toBeVisible();
    expect(within(dialog).queryByText("Unprocessable Content")).toBeNull();
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Keep candidate" }),
    );
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    dialog = await openDialog("Dismiss");
    expect(within(dialog).getByLabelText(/^Reason/)).toHaveValue("");
    expect(within(dialog).queryByText("Too vague.")).toBeNull();
  });

  it.each([
    {
      name: "a refusal with no field",
      errors: [],
      detail: "The candidate was already decided.",
    },
    {
      name: "a refused reason beside another field",
      errors: [
        { pointer: "/body/reason", detail: "Too vague." },
        { pointer: "/body/other", detail: "Unknown member." },
      ],
      detail: "The request is invalid.",
    },
  ])("shows $name in an alert", async ({ errors, detail }) => {
    renderPage(candidate(), {
      dismiss: () =>
        HttpResponse.json(
          {
            type: "urn:dc:problem:candidate-closed",
            title: "Refused",
            status: 409,
            detail,
            errors,
          },
          {
            status: 409,
            headers: { "content-type": "application/problem+json" },
          },
        ),
    });
    const dialog = await openDialog("Dismiss");
    await userEvent.type(within(dialog).getByLabelText(/^Reason/), "x");
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Dismiss candidate" }),
    );
    expect(await within(dialog).findByText(detail)).toBeVisible();
  });
});

describe("Merge dialog", () => {
  const SEARCH = "Search open candidates";

  it("says when no candidate matches", async () => {
    renderPage(candidate({ partition_folder_id: "empty-id" }));
    const dialog = await openDialog("Merge into…");
    await userEvent.click(
      within(dialog).getByRole("combobox", { name: SEARCH }),
    );
    await userEvent.type(
      within(dialog).getByRole("combobox", { name: SEARCH }),
      "zz",
    );
    expect(
      await screen.findByText(glossaryCopy.candidateActions.mergeNoMatch, {
        selector: ":not([aria-live])",
      }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("option")).toBeNull();
  });

  it("drops the pick when the text changes or is cleared", async () => {
    const { calls } = renderPage(candidate());
    const dialog = await openDialog("Merge into…");
    const search = within(dialog).getByRole("combobox", { name: SEARCH });
    const merge = within(dialog).getByRole("button", { name: "Merge" });
    const required = "Choose the candidate to merge into.";
    await userEvent.type(search, "cu");
    await userEvent.click(
      await screen.findByRole("option", { name: /cust_id/ }),
    );
    expect(search).toHaveValue("cust_id");
    await userEvent.type(search, "x");
    await userEvent.click(merge);
    expect(within(dialog).getByText(required)).toBeVisible();
    await userEvent.clear(search);
    await userEvent.type(search, "cu");
    await userEvent.click(
      await screen.findByRole("option", { name: /cust_id/ }),
    );
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Clear search" }),
    );
    expect(search).toHaveValue("");
    await userEvent.click(merge);
    expect(within(dialog).getByText(required)).toBeVisible();
    expect(calls.merge).toEqual([]);
  });

  it("cannot be closed while the merge runs", async () => {
    const pending = held(() =>
      HttpResponse.json(candidate({ id: "c-2", label: "cust_id" })),
    );
    renderPage(candidate(), { merge: pending.handler });
    const dialog = await openDialog("Merge into…");
    await userEvent.type(
      within(dialog).getByRole("combobox", { name: SEARCH }),
      "cu",
    );
    await userEvent.click(
      await screen.findByRole("option", { name: /cust_id/ }),
    );
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Merge" }),
    );
    const keep = within(dialog).getByRole("button", { name: "Keep candidate" });
    await waitFor(() => {
      expect(keep).toBeDisabled();
    });
    await userEvent.keyboard("{Escape}");
    expect(screen.getByRole("dialog")).toBeVisible();
    pending.release();
    expect(
      await screen.findByRole("heading", { level: 1, name: "cust_id" }),
    ).toBeVisible();
  });

  it("closes with Keep candidate and opens empty again", async () => {
    const { calls } = renderPage(candidate());
    let dialog = await openDialog("Merge into…");
    await userEvent.type(
      within(dialog).getByRole("combobox", { name: SEARCH }),
      "cu",
    );
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Keep candidate" }),
    );
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    dialog = await openDialog("Merge into…");
    expect(within(dialog).getByRole("combobox", { name: SEARCH })).toHaveValue(
      "",
    );
    expect(calls.merge).toEqual([]);
  });
});
