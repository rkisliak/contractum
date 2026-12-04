// "Mark intentionally not bound" on a finding: where the row action is offered, the required
// reason, the one edit handed to the editor, a refused edit and the dialog starting fresh.
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ToastProvider } from "@/components/Toast";
import type { UnifiedFinding } from "@/features/contracts/report";
import { meaningCopy } from "../meaningCopy";
import type { TextEdit } from "./columnEdit";
import { useOptOutAction } from "./OptOutAction";

const copy = meaningCopy.optOut;
const DOC = [
  "apiVersion: v3.1.0",
  "kind: DataContract",
  "schema:",
  "  - name: orders",
  "    properties:",
  "      - name: order_id",
  "        logicalType: string",
  "",
].join("\n");

function finding(overrides: Partial<UnifiedFinding> = {}): UnifiedFinding {
  return {
    id: "f-1",
    group: "blocking",
    severity: "Error",
    source: "Platform check",
    ruleKey: "glossary-binding-required",
    message: "Bind this column.",
    pointer: "/schema/0/properties/0",
    mode: null,
    paused: false,
    ...overrides,
  };
}

function Harness({
  row,
  enabled,
  applyEdit,
}: {
  row: UnifiedFinding;
  enabled: boolean;
  applyEdit: (edit: TextEdit) => void;
}) {
  const { action, dialog } = useOptOutAction({
    text: DOC,
    language: "yaml",
    enabled,
    applyEdit,
  });
  return (
    <>
      {action(row)}
      {dialog}
    </>
  );
}

function setup(row = finding(), enabled = true) {
  const applyEdit = vi.fn<(edit: TextEdit) => void>();
  render(
    <ToastProvider>
      <Harness row={row} enabled={enabled} applyEdit={applyEdit} />
    </ToastProvider>,
  );
  return { applyEdit, user: userEvent.setup() };
}

async function openDialog(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("button", { name: copy.action }));
  return screen.findByRole("dialog", { name: copy.title });
}

describe("useOptOutAction", () => {
  it.each([
    ["a stale or read-only draft", finding(), false],
    ["another rule", finding({ ruleKey: "owner-required" }), true],
  ])("offers nothing for %s", (_, row, enabled) => {
    setup(row, enabled);
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("requires a reason, then hands the editor one edit holding it", async () => {
    const { applyEdit, user } = setup();
    const dialog = await openDialog(user);
    const confirm = within(dialog).getByRole("button", { name: copy.confirm });
    await user.click(confirm);
    expect(within(dialog).getByText(copy.reasonRequired)).toBeVisible();
    expect(within(dialog).getByRole("textbox")).toHaveFocus();
    expect(applyEdit).not.toHaveBeenCalled();
    await user.type(within(dialog).getByRole("textbox"), "A technical key.");
    await user.click(confirm);
    expect(applyEdit).toHaveBeenCalledOnce();
    expect(JSON.stringify(applyEdit.mock.calls[0]?.[0])).toContain(
      "A technical key.",
    );
    expect(await screen.findByText(copy.done)).toBeVisible();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("says that the edit was refused and stays open", async () => {
    const { applyEdit, user } = setup(
      finding({ pointer: "/schema/5/properties/0" }),
    );
    const dialog = await openDialog(user);
    await user.type(within(dialog).getByRole("textbox"), "Key");
    await user.click(
      within(dialog).getByRole("button", { name: copy.confirm }),
    );
    expect(within(dialog).getByText(copy.refused)).toBeVisible();
    expect(applyEdit).not.toHaveBeenCalled();
  });

  it.each(["cancel", "escape"])(
    "closes with %s and opens empty again",
    async (way) => {
      const { applyEdit, user } = setup();
      let dialog = await openDialog(user);
      await user.type(within(dialog).getByRole("textbox"), "Key");
      if (way === "cancel")
        await user.click(
          within(dialog).getByRole("button", { name: copy.cancel }),
        );
      else await user.keyboard("{Escape}");
      await waitFor(() => {
        expect(screen.queryByRole("dialog")).toBeNull();
      });
      dialog = await openDialog(user);
      expect(within(dialog).getByRole("textbox")).toHaveValue("");
      expect(applyEdit).not.toHaveBeenCalled();
    },
  );
});
