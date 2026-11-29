// The write-only secret control (MAIL-04): every state, the absence of any stored value, copy
// button and Web Storage use, and the 256-byte limit.
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { MailSecretState } from "@/api/types";
import { SecretField, type SecretSlot } from "./SecretField";

afterEach(() => {
  vi.restoreAllMocks();
});

function Harness({
  serverState,
  destinationChanged = false,
  slot = "smtp_password",
  label = "Password",
  error,
  onValue,
}: {
  serverState: MailSecretState;
  destinationChanged?: boolean;
  slot?: SecretSlot;
  label?: string;
  error?: string;
  onValue?: (value: string) => void;
}) {
  const [value, setValue] = useState("");
  return (
    <SecretField
      label={label}
      slot={slot}
      serverState={serverState}
      destinationChanged={destinationChanged}
      value={value}
      error={error}
      onChange={(next) => {
        setValue(next);
        onValue?.(next);
      }}
    />
  );
}

describe("SecretField", () => {
  it("not set: an empty required field with the Not set badge and no Replace button", () => {
    render(<Harness serverState="not-set" />);
    const input = screen.getByLabelText("Password");
    expect(input).toHaveValue("");
    expect(input).toHaveAttribute("autocomplete", "new-password");
    expect(screen.getByText("Not set")).toBeInTheDocument();
    expect(input).toHaveAccessibleDescription("Required.");
    expect(screen.queryByRole("button", { name: /Replace/ })).toBeNull();
  });

  it("set: a read-only row with no input at all, the Set badge, the helper and Replace", () => {
    const { container } = render(<Harness serverState="set" />);
    expect(container.querySelectorAll("input")).toHaveLength(0);
    const row = screen.getByRole("group", { name: "Password" });
    expect(row).toHaveAccessibleDescription(
      "Stored encrypted. It cannot be shown again.",
    );
    expect(screen.getByText("Set")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Replace password" }),
    ).toBeInTheDocument();
    expect(screen.queryByText("Not set")).toBeNull();
  });

  it("replacing: an empty New password field and Keep current password, which discards what was typed", async () => {
    const user = userEvent.setup();
    const seen: string[] = [];
    render(
      <Harness
        serverState="set"
        onValue={(value) => {
          seen.push(value);
        }}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Replace password" }));
    const input = screen.getByLabelText("New password");
    expect(input).toHaveValue("");
    expect(input).toHaveAttribute("autocomplete", "new-password");
    await user.type(input, "hunter2");
    expect(input).toHaveValue("hunter2");
    await user.click(
      screen.getByRole("button", { name: "Keep current password" }),
    );
    expect(seen.at(-1)).toBe("");
    expect(screen.queryByLabelText("New password")).toBeNull();
    expect(screen.getByRole("group", { name: "Password" })).toBeInTheDocument();
    expect(screen.getByText("Set")).toBeInTheDocument();
  });

  it("destination changed with a stored secret: required empty field, Enter it again, no Keep button", () => {
    render(<Harness serverState="set" destinationChanged />);
    const input = screen.getByLabelText("Password");
    expect(input).toHaveValue("");
    expect(screen.getByText("Enter it again")).toBeInTheDocument();
    expect(input).toHaveAccessibleDescription(
      "You changed the server, sign-in details or mailbox, so enter this again. The stored value is never sent to a new destination.",
    );
    expect(screen.queryByRole("button", { name: /Keep current/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /Replace/ })).toBeNull();
    expect(screen.queryByText("Set")).toBeNull();
  });

  it("destination changed after Replace was pressed still drops the Keep button", async () => {
    const user = userEvent.setup();
    const { rerender } = render(
      <SecretField
        label="Password"
        slot="smtp_password"
        serverState="set"
        destinationChanged={false}
        value=""
        onChange={() => undefined}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Replace password" }));
    expect(
      screen.getByRole("button", { name: "Keep current password" }),
    ).toBeInTheDocument();
    rerender(
      <SecretField
        label="Password"
        slot="smtp_password"
        serverState="set"
        destinationChanged
        value=""
        onChange={() => undefined}
      />,
    );
    expect(screen.queryByRole("button", { name: /Keep current/ })).toBeNull();
    expect(screen.getByText("Enter it again")).toBeInTheDocument();
  });

  it("typed while the destination differed, the value stays visible when the destination goes back", async () => {
    const user = userEvent.setup();
    const seen: string[] = [];
    const onValue = (value: string) => {
      seen.push(value);
    };
    const { rerender } = render(
      <Harness serverState="set" destinationChanged onValue={onValue} />,
    );
    await user.type(screen.getByLabelText("Password"), "hunter2");
    rerender(
      <Harness
        serverState="set"
        destinationChanged={false}
        onValue={onValue}
      />,
    );
    // The parent still holds "hunter2" and would submit it, so the row must not read Set.
    expect(screen.queryByText("Set")).toBeNull();
    expect(screen.getByLabelText("New password")).toHaveValue("hunter2");
    await user.click(
      screen.getByRole("button", { name: "Keep current password" }),
    );
    expect(seen.at(-1)).toBe("");
    expect(screen.getByText("Set")).toBeInTheDocument();
    expect(screen.queryByLabelText("New password")).toBeNull();
  });

  it("unreadable: the same as having to enter it again", () => {
    render(<Harness serverState="unreadable" />);
    expect(screen.getByLabelText("Password")).toHaveValue("");
    expect(screen.getByText("Enter it again")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Keep current/ })).toBeNull();
  });

  it("the client secret uses autocomplete off and its own button names", async () => {
    const user = userEvent.setup();
    render(
      <Harness
        serverState="set"
        slot="graph_client_secret"
        label="Client secret"
      />,
    );
    await user.click(
      screen.getByRole("button", { name: "Replace client secret" }),
    );
    expect(screen.getByLabelText("New client secret")).toHaveAttribute(
      "autocomplete",
      "off",
    );
    expect(
      screen.getByRole("button", { name: "Keep current client secret" }),
    ).toBeInTheDocument();
  });

  it("refuses more than 256 UTF-8 bytes and accepts exactly 256", async () => {
    const user = userEvent.setup();
    render(<Harness serverState="not-set" />);
    const input = screen.getByLabelText("Password");
    // "é" is two bytes: 128 of them are exactly 256 bytes.
    await user.click(input);
    await user.paste("é".repeat(128));
    expect(
      screen.queryByText("The secret can be at most 256 bytes."),
    ).toBeNull();
    await user.paste("é");
    expect(
      screen.getByText("The secret can be at most 256 bytes."),
    ).toBeInTheDocument();
    expect(input).toHaveAttribute("aria-invalid", "true");
  });

  it("shows the parent's error under the field", () => {
    render(
      <Harness
        serverState="not-set"
        error="Enter a value or keep the current one."
      />,
    );
    expect(
      screen.getByText("Enter a value or keep the current one."),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Password")).toHaveAttribute(
      "aria-invalid",
      "true",
    );
  });

  it("renders no copy button and never touches Web Storage, in any state", async () => {
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    const getItem = vi.spyOn(Storage.prototype, "getItem");
    const user = userEvent.setup();
    const states: [MailSecretState, boolean][] = [
      ["not-set", false],
      ["set", false],
      ["set", true],
      ["unreadable", false],
    ];
    for (const [serverState, destinationChanged] of states) {
      const { unmount } = render(
        <Harness
          serverState={serverState}
          destinationChanged={destinationChanged}
        />,
      );
      const field = screen.queryByLabelText("Password");
      if (field) await user.type(field, "typed-secret");
      expect(screen.queryByRole("button", { name: /copy/i })).toBeNull();
      unmount();
    }
    expect(setItem).not.toHaveBeenCalled();
    expect(getItem).not.toHaveBeenCalled();
  });

  it("drops what was typed with the component: nothing of it remains in the document after unmount", async () => {
    const user = userEvent.setup();
    const { unmount } = render(<Harness serverState="not-set" />);
    await user.type(screen.getByLabelText("Password"), "canary-secret-value");
    unmount();
    expect(document.body.textContent).not.toContain("canary-secret-value");
    expect(document.body.innerHTML).not.toContain("canary-secret-value");
  });
});
