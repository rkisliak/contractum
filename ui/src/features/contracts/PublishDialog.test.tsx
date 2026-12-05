// The publish dialog's change summary for answers the editor journeys do not give: a comparison
// without a required bump and one naming a bump this build does not know.
import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { renderWithApi } from "@/test/governance-hooks";
import { http, HttpResponse, server } from "@/test/msw";
import { PublishDialog } from "./PublishDialog";

function mount(requiredBump: string | null) {
  server.use(
    http.get("*/api/v1/contracts/contracts/c-1/diff", () =>
      HttpResponse.json({
        required_bump: requiredBump,
        counts: {},
        changes: [],
      }),
    ),
  );
  renderWithApi(
    <PublishDialog
      open
      onOpenChange={() => {}}
      contractId="c-1"
      draftId="d-1"
      declared="1.0.1"
      latest="1.0.0"
      documentStatus="active"
      busy={false}
      problem={null}
      onPublish={() => {}}
    />,
  );
}

describe("publish dialog change summary", () => {
  it("names no bump when the comparison gives none", async () => {
    mount(null);
    expect(await screen.findByText(/^Needs a\s+bump$/)).toBeVisible();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("does not call the declared bump too small for an unknown one", async () => {
    mount("epoch");
    expect(await screen.findByText("Needs a epoch bump")).toBeVisible();
    expect(screen.queryByText(/This change needs/)).toBeNull();
  });
});
