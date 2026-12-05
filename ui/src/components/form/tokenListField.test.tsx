// TokenListField: Enter, a comma, a pasted list and leaving the input add chips; Backspace in the
// empty input and the "Remove {value}" buttons remove them; duplicates, the limit and a validator
// refuse a value and keep it typed; every change is announced in the polite live region.
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import { TokenListField, type TokenListFieldProps } from "@/components/form";

const messages = {
  duplicate: (value: string) => `“${value}” is already in the list.`,
  tooMany: (max: number) => `You can add up to ${String(max)}.`,
};

function Harness(
  props: Partial<Omit<TokenListFieldProps, "values" | "onChange">> & {
    initial?: string[];
  },
) {
  const { initial = [], ...rest } = props;
  const [values, setValues] = useState<string[]>(initial);
  return (
    <>
      <TokenListField
        id="synonyms"
        label="Synonyms"
        helper="Other names people use. Press Enter after each."
        itemLabel="synonym"
        messages={messages}
        {...rest}
        values={values}
        onChange={setValues}
      />
      <div data-testid="values" hidden>
        {values.join("|")}
      </div>
      <button type="button">Elsewhere</button>
    </>
  );
}

const values = () => screen.getByTestId("values").textContent;
const live = () => screen.getByRole("status");

describe("TokenListField", () => {
  it("adds a chip on Enter and on a comma, and announces each", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    const input = screen.getByRole("textbox", { name: "Synonyms" });
    await user.type(input, "client{Enter}");
    expect(values()).toBe("client");
    expect(live()).toHaveTextContent("Added synonym client");
    expect(input).toHaveValue("");
    await user.type(input, " customer ,");
    expect(values()).toBe("client|customer");
    expect(live()).toHaveTextContent("Added synonym customer");
    const list = screen.getByRole("list", { name: "Synonyms" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(2);
  });

  it("does not submit the surrounding form on Enter", async () => {
    const user = userEvent.setup();
    let submitted = 0;
    render(
      <form
        onSubmit={(event) => {
          event.preventDefault();
          submitted += 1;
        }}
      >
        <Harness />
      </form>,
    );
    await user.type(
      screen.getByRole("textbox", { name: "Synonyms" }),
      "client{Enter}",
    );
    expect(submitted).toBe(0);
  });

  it("removes the last chip with Backspace in the empty input", async () => {
    const user = userEvent.setup();
    render(<Harness initial={["client", "customer"]} />);
    await user.type(
      screen.getByRole("textbox", { name: "Synonyms" }),
      "{Backspace}",
    );
    expect(values()).toBe("client");
    expect(live()).toHaveTextContent("Removed synonym customer");
  });

  it("keeps Backspace for the text while something is typed", async () => {
    const user = userEvent.setup();
    render(<Harness initial={["client"]} />);
    const input = screen.getByRole("textbox", { name: "Synonyms" });
    await user.type(input, "ab{Backspace}");
    expect(input).toHaveValue("a");
    expect(values()).toBe("client");
  });

  it("removes a chip with its button and puts focus back in the input", async () => {
    const user = userEvent.setup();
    render(<Harness initial={["client", "customer"]} />);
    await user.click(screen.getByRole("button", { name: "Remove client" }));
    expect(values()).toBe("customer");
    expect(live()).toHaveTextContent("Removed synonym client");
    expect(screen.getByRole("textbox", { name: "Synonyms" })).toHaveFocus();
  });

  it("renders no list without values", () => {
    render(<Harness />);
    expect(screen.queryByRole("list")).toBeNull();
  });

  it("adds what was typed after a press elsewhere ends", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.type(
      screen.getByRole("textbox", { name: "Synonyms" }),
      "patron",
    );
    await user.pointer({
      keys: "[MouseLeft>]",
      target: screen.getByRole("button", { name: "Elsewhere" }),
    });
    // The input lost focus, but the chip waits for the press to end.
    expect(values()).toBe("");
    await user.pointer({ keys: "[/MouseLeft]" });
    await waitFor(() => {
      expect(values()).toBe("patron");
    });
  });

  it("adds what was typed at once when the input is left with Tab", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.type(
      screen.getByRole("textbox", { name: "Synonyms" }),
      "patron",
    );
    await user.tab();
    expect(values()).toBe("patron");
  });

  it("splits a pasted list on commas and line breaks", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(screen.getByRole("textbox", { name: "Synonyms" }));
    await user.paste("client, customer\npatron");
    expect(values()).toBe("client|customer|patron");
    expect(live()).toHaveTextContent("Added synonym client, customer, patron");
  });

  it("pastes a single value as text", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    const input = screen.getByRole("textbox", { name: "Synonyms" });
    await user.click(input);
    await user.paste("client");
    expect(input).toHaveValue("client");
    expect(values()).toBe("");
  });

  it("refuses a duplicate and keeps it typed with a message", async () => {
    const user = userEvent.setup();
    render(<Harness initial={["client"]} />);
    const input = screen.getByRole("textbox", { name: "Synonyms" });
    await user.type(input, "client{Enter}");
    expect(values()).toBe("client");
    expect(input).toHaveValue("client");
    expect(input).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByRole("alert")).toHaveTextContent(
      "“client” is already in the list.",
    );
    await user.type(input, "s");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("refuses a value past the limit", async () => {
    const user = userEvent.setup();
    render(<Harness initial={["a", "b"]} max={2} />);
    await user.type(
      screen.getByRole("textbox", { name: "Synonyms" }),
      "c{Enter}",
    );
    expect(values()).toBe("a|b");
    expect(screen.getByRole("alert")).toHaveTextContent("You can add up to 2.");
  });

  it("refuses what the validator refuses, after adding the values before it", async () => {
    const user = userEvent.setup();
    render(
      <Harness
        validate={(value) => (value === "bad" ? "Not this one." : undefined)}
      />,
    );
    await user.click(screen.getByRole("textbox", { name: "Synonyms" }));
    await user.paste("good,bad,later");
    expect(values()).toBe("good");
    expect(screen.getByRole("textbox", { name: "Synonyms" })).toHaveValue(
      "bad,later",
    );
    expect(screen.getByRole("alert")).toHaveTextContent("Not this one.");
    expect(live()).toHaveTextContent("Added synonym good");
  });

  it("shows an error from outside before its own", () => {
    render(<Harness error="Fix this list." />);
    expect(screen.getByRole("alert")).toHaveTextContent("Fix this list.");
  });

  it("draws monospace values in the code font", () => {
    render(<Harness initial={["C-000123"]} monospace label="Examples" />);
    const chip = within(
      screen.getByRole("list", { name: "Examples" }),
    ).getByText("C-000123");
    expect(chip.className).toMatch(/mono/);
    expect(screen.getByRole("textbox", { name: "Examples" }).className).toMatch(
      /mono/,
    );
  });

  it("keeps spaces when trim is off", async () => {
    const user = userEvent.setup();
    render(<Harness trim={false} />);
    await user.type(
      screen.getByRole("textbox", { name: "Synonyms" }),
      " a {Enter}",
    );
    expect(values()).toBe(" a ");
  });
});

describe("TokenListField with an empty entry in a pasted list", () => {
  it("skips it and adds the others", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(screen.getByRole("textbox", { name: "Synonyms" }));
    await user.paste("client,,customer");
    expect(values()).toBe("client|customer");
  });
});
