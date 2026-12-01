// The picker's insert edit writes one term column into a draft and touches no other byte: removing
// the inserted text from the result gives the original buffer, and the result parses to the old
// document plus exactly termToOdcsProperty for the buffer's own apiVersion.
import { parse } from "yaml";
import { describe, expect, it } from "vitest";
import { termToOdcsProperty } from "../odcs";
import {
  applyTextEdit,
  insertColumnEdit,
  isEditRefusal,
  type EditRefusal,
  type TextEdit,
} from "./columnEdit";
import { ORIGIN, term } from "./testTerms";

function expectEdit(value: TextEdit | EditRefusal): TextEdit {
  if (isEditRefusal(value)) throw new Error(`refused: ${value.reason}`);
  return value;
}

/** The edit is a pure insertion: cutting the inserted text out gives the original. */
function expectByteFaithful(original: string, edit: TextEdit): string {
  expect(edit.length).toBe(0);
  const next = applyTextEdit(original, edit);
  expect(
    next.slice(0, edit.offset) + next.slice(edit.offset + edit.text.length),
  ).toBe(original);
  return next;
}

const YAML_32 = `apiVersion: v3.2.0
kind: DataContract
id: orders
# the orders table
schema:
  - name: orders
    properties:
      - name: order_id
        logicalType: string # the key
      - name: amount
        logicalType: number
    description: Orders.
`;

describe("insertColumnEdit on a YAML 3.2.0 draft (tracer)", () => {
  const property = termToOdcsProperty(term(), "v3.2.0", { origin: ORIGIN });

  it("appends the term's column to the schema object holding the cursor", () => {
    const cursor = YAML_32.indexOf("description: Orders");
    const edit = expectEdit(
      insertColumnEdit(YAML_32, "yaml", cursor, term(), { origin: ORIGIN }),
    );
    const next = expectByteFaithful(YAML_32, edit);
    const doc = parse(next) as { schema: { properties: unknown[] }[] };
    expect(doc.schema[0]?.properties).toHaveLength(3);
    expect(doc.schema[0]?.properties[2]).toEqual(property);
    expect(edit.text).not.toContain("#");
    // The new item uses the indentation of the existing items.
    expect(edit.text.startsWith("      - name: customer_id\n")).toBe(true);
    expect(next).toContain("# the orders table\n");
    expect(next).toContain("logicalType: string # the key\n");
  });

  it("puts the column right after the column under the cursor", () => {
    const cursor = YAML_32.indexOf("logicalType: string");
    const edit = expectEdit(
      insertColumnEdit(YAML_32, "yaml", cursor, term(), { origin: ORIGIN }),
    );
    const next = expectByteFaithful(YAML_32, edit);
    const doc = parse(next) as {
      schema: { properties: { name: string }[] }[];
    };
    expect(doc.schema[0]?.properties.map((column) => column.name)).toEqual([
      "order_id",
      "customer_id",
      "amount",
    ]);
    expect(doc.schema[0]?.properties[1]).toEqual(property);
  });
});
