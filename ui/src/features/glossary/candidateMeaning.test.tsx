// The candidate's meaning form: the name rule is checked before anything is sent, Cancel leaves
// the meaning as it was, and the server's refusals land on their fields or in an alert.
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { tokenStore } from "@/auth/tokenStore";
import { NAME_RULE_MESSAGE } from "@/components/form/nameRule";
import { http, HttpResponse } from "@/test/msw";
import { makeFolder, renderApp, rootFolder } from "@/test/renderApp";
import { meaningBody } from "./CandidateMeaningForm";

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

const candidate = {
  id: "c-1",
  label: "customer_id",
  logical_type: "string",
  partition_folder_id: "acme-id",
  sample_keys: [],
  state: "open",
  can_act: true,
  meaning: null,
  merged_into_id: null,
  term_id: null,
  evidence: [],
};

async function open(patch: () => Response) {
  const sent: unknown[] = [];
  renderApp("/glossary/candidates/c-1", {
    folders: [rootFolder, acme],
    permissions: ["folder:read", "glossary:read", "glossary:curate"],
    handlers: [
      http.get("*/api/v1/glossary/similar", () =>
        HttpResponse.json({ items: [] }),
      ),
      http.get("*/api/v1/glossary/candidates/:id", () =>
        HttpResponse.json(candidate),
      ),
      http.get("*/api/v1/glossary/candidates", () =>
        HttpResponse.json({ items: [], next_cursor: null }),
      ),
      http.patch("*/api/v1/glossary/candidates/:id", async ({ request }) => {
        sent.push(await request.json());
        return patch();
      }),
    ],
  });
  const user = userEvent.setup();
  const card = await screen.findByRole("region", { name: /meaning/i });
  const edit = card.querySelector("button");
  if (!edit) throw new Error("no edit button");
  await user.click(edit);
  return { user, sent };
}

const nameBox = () => screen.getByRole("textbox", { name: /^Name/ });
const save = () => screen.getByRole("button", { name: /^Save/ });

const refusal = (errors: { pointer: string; detail: string }[]) => () =>
  HttpResponse.json(
    {
      type: "urn:dc:problem:validation-error",
      title: "Validation failed",
      status: 422,
      errors,
    },
    { status: 422, headers: { "content-type": "application/problem+json" } },
  );

describe("candidate meaning form", () => {
  it("clears every empty part", () => {
    expect(meaningBody({ name: " ", definition: "", logicalType: "" })).toEqual(
      { name: null, definition: null, logical_type: null },
    );
  });

  it("refuses a name the rule forbids without a request, then cancels", async () => {
    const { user, sent } = await open(refusal([]));
    await user.type(nameBox(), "x 😀");
    await user.click(save());
    expect(screen.getByText(NAME_RULE_MESSAGE)).toBeVisible();
    expect(sent).toEqual([]);
    await user.click(screen.getByRole("button", { name: /Cancel|Keep/ }));
    expect(screen.queryByRole("textbox", { name: /^Name/ })).toBeNull();
  });

  it("puts a field refusal on its field and the rest in the alert", async () => {
    const { user, sent } = await open(
      refusal([
        { pointer: "/body/definition", detail: "Too vague." },
        { pointer: "/body/other", detail: "Something else." },
      ]),
    );
    await user.click(save());
    expect(await screen.findByText("Validation failed")).toBeVisible();
    expect(screen.getByRole("textbox", { name: /Definition/ })).toHaveAttribute(
      "aria-invalid",
      "true",
    );
    expect(sent).toHaveLength(1);
  });
});
