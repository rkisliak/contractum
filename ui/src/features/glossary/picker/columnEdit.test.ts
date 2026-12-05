// The picker's insert edit writes one term column into a draft and touches no other byte: removing
// the inserted text from the result gives the original buffer, and the result parses to the old
// document plus exactly termToOdcsProperty for the buffer's own apiVersion.
import { parse } from "yaml";
import { describe, expect, it } from "vitest";
import { termToOdcsProperty } from "../odcs";
import {
  applyTextEdit,
  bindColumnEdit,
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
  expect(edit).toHaveLength(0);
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

type Doc = {
  schema: {
    properties?: Record<string, unknown>[];
  }[];
};

function insert(
  text: string,
  language: "yaml" | "json",
  cursorAt: string | number,
  overrides = {},
) {
  const cursor =
    typeof cursorAt === "number" ? cursorAt : text.indexOf(cursorAt);
  if (cursor < 0) throw new Error(`no ${String(cursorAt)} in the buffer`);
  return insertColumnEdit(text, language, cursor, term(overrides), {
    origin: ORIGIN,
  });
}

function parsed(text: string, language: "yaml" | "json"): Doc {
  return (language === "json" ? JSON.parse(text) : parse(text)) as Doc;
}

const jsonDraft = (indent: string | number, eol = "\n") =>
  JSON.stringify(
    {
      apiVersion: "v3.2.0",
      kind: "DataContract",
      id: "orders",
      schema: [
        {
          name: "orders",
          properties: [
            { name: "order_id", logicalType: "string" },
            { name: "amount", logicalType: "number" },
          ],
        },
        { name: "empty" },
      ],
    },
    null,
    indent,
  ).replace(/\n/g, eol) + eol;

describe("insertColumnEdit on JSON drafts", () => {
  const property = termToOdcsProperty(term(), "v3.2.0", { origin: ORIGIN });

  it.each([
    ["2 spaces", 2, "  "],
    ["4 spaces", 4, "    "],
    ["tabs", "\t", "\t"],
  ])("appends to an existing properties array (%s)", (_name, indent, unit) => {
    const text = jsonDraft(indent);
    const edit = expectEdit(insert(text, "json", '"name": "orders"'));
    const next = expectByteFaithful(text, edit);
    expect(parsed(next, "json").schema[0]?.properties?.[2]).toEqual(property);
    // The new item is indented like its siblings.
    expect(edit.text).toContain(`\n${unit.repeat(4)}{`);
  });

  it("inserts after the column under the cursor", () => {
    const text = jsonDraft(2);
    const edit = expectEdit(insert(text, "json", '"order_id"'));
    const next = expectByteFaithful(text, edit);
    expect(
      parsed(next, "json").schema[0]?.properties?.map((column) => column.name),
    ).toEqual(["order_id", "customer_id", "amount"]);
  });

  it("adds the properties key to a schema object without one", () => {
    const text = jsonDraft(2);
    const edit = expectEdit(insert(text, "json", '"name": "empty"'));
    const next = expectByteFaithful(text, edit);
    expect(parsed(next, "json").schema[1]?.properties).toEqual([property]);
  });

  it("keeps CRLF line endings", () => {
    const text = jsonDraft(2, "\r\n");
    const edit = expectEdit(insert(text, "json", '"name": "orders"'));
    expectByteFaithful(text, edit);
    expect(edit.text).toContain("\r\n");
    expect(edit.text.replace(/\r\n/g, "")).not.toContain("\n");
  });
});

const NESTED_YAML = `apiVersion: v3.2.0
kind: DataContract
id: orders
schema:
  - name: orders
    properties:
      - name: address
        logicalType: object
        properties:
          - name: street
            logicalType: string
      - name: tags
        logicalType: array
        items:
          logicalType: object
          properties:
            - name: label
              logicalType: string
`;

describe("insertColumnEdit into nested properties and items", () => {
  const property = termToOdcsProperty(term(), "v3.2.0", { origin: ORIGIN });

  type Nested = {
    schema: {
      properties: {
        properties?: unknown[];
        items?: { properties: unknown[] };
      }[];
    }[];
  };

  it("adds after a nested column of an object property (YAML)", () => {
    const edit = expectEdit(insert(NESTED_YAML, "yaml", "name: street"));
    const next = parse(expectByteFaithful(NESTED_YAML, edit)) as Nested;
    expect(next.schema[0]?.properties[0]?.properties).toEqual([
      { name: "street", logicalType: "string" },
      property,
    ]);
  });

  it("adds after a column of an array's items (YAML)", () => {
    const edit = expectEdit(insert(NESTED_YAML, "yaml", "name: label"));
    const next = parse(expectByteFaithful(NESTED_YAML, edit)) as Nested;
    expect(next.schema[0]?.properties[1]?.items?.properties).toEqual([
      { name: "label", logicalType: "string" },
      property,
    ]);
  });

  it("appends to the items' properties when the cursor is on items itself (YAML)", () => {
    const at = NESTED_YAML.indexOf(
      "logicalType: object",
      NESTED_YAML.indexOf("items:"),
    );
    const edit = expectEdit(insert(NESTED_YAML, "yaml", at));
    const next = parse(expectByteFaithful(NESTED_YAML, edit)) as Nested;
    expect(next.schema[0]?.properties[1]?.items?.properties).toHaveLength(2);
  });

  it("adds into nested properties and items (JSON)", () => {
    const text = JSON.stringify(parse(NESTED_YAML), null, 2) + "\n";
    const first = expectEdit(insert(text, "json", '"street"'));
    const afterFirst = expectByteFaithful(text, first);
    expect(
      (JSON.parse(afterFirst) as Nested).schema[0]?.properties[0]?.properties,
    ).toHaveLength(2);
    const second = expectEdit(insert(text, "json", '"label"'));
    const afterSecond = expectByteFaithful(text, second);
    expect(
      (JSON.parse(afterSecond) as Nested).schema[0]?.properties[1]?.items
        ?.properties,
    ).toEqual([{ name: "label", logicalType: "string" }, property]);
  });
});

describe("insertColumnEdit per ODCS version", () => {
  const v31 = YAML_32.replace("v3.2.0", "v3.1.0");

  it("writes a quality invalidValues check and no enum or synonyms on v3.1.0", () => {
    const edit = expectEdit(insert(v31, "yaml", "description: Orders"));
    const next = parsed(expectByteFaithful(v31, edit), "yaml");
    const column = next.schema[0]?.properties?.[2];
    expect(column).toEqual(
      termToOdcsProperty(term(), "v3.1.0", { origin: ORIGIN }),
    );
    expect(column).toHaveProperty("quality");
    expect(column).not.toHaveProperty("enum");
    expect(column).not.toHaveProperty("synonyms");
  });

  it("writes enum and synonyms on v3.2.0", () => {
    const edit = expectEdit(insert(YAML_32, "yaml", "description: Orders"));
    const column = parsed(expectByteFaithful(YAML_32, edit), "yaml").schema[0]
      ?.properties?.[2];
    expect(column).toHaveProperty("enum");
    expect(column).toHaveProperty("synonyms");
    expect(column).not.toHaveProperty("quality");
  });

  it.each([
    ["another version", YAML_32.replace("v3.2.0", "v3.0.2")],
    ["no apiVersion", YAML_32.replace("apiVersion: v3.2.0\n", "")],
  ])("refuses %s", (_name, text) => {
    expect(insert(text, "yaml", "description: Orders")).toEqual({
      reason: "unsupported-api-version",
    });
  });
});

describe("insertColumnEdit keeps the buffer's own bytes", () => {
  it("keeps CRLF in YAML", () => {
    const text = YAML_32.replace(/\n/g, "\r\n");
    const edit = expectEdit(insert(text, "yaml", "description: Orders"));
    expectByteFaithful(text, edit);
    expect(edit.text.replace(/\r\n/g, "")).not.toContain("\n");
  });

  it("inserts well-formed YAML into a buffer without a final newline", () => {
    const text = `apiVersion: v3.2.0
schema:
  - name: orders
    properties:
      - name: order_id`;
    const edit = expectEdit(insert(text, "yaml", "name: order_id"));
    const next = expectByteFaithful(text, edit);
    expect(parsed(next, "yaml").schema[0]?.properties).toHaveLength(2);
  });

  it("adds a properties key to a YAML schema object without one", () => {
    const text = `apiVersion: v3.2.0
schema:
  - name: orders # the table
    description: Orders.

# trailing comment
`;
    const edit = expectEdit(insert(text, "yaml", "name: orders"));
    const next = expectByteFaithful(text, edit);
    expect(
      edit.text.startsWith("    properties:\n      - name: customer_id"),
    ).toBe(true);
    expect(parsed(next, "yaml").schema[0]?.properties).toHaveLength(1);
  });

  it("quotes term text that would break YAML", () => {
    const hostile = {
      name: "a: b # c",
      meaning: "line one\n- not: an item\n'quoted' \"double\"",
      examples: ["- x", "#y", "key: value"],
    };
    const edit = expectEdit(
      insert(YAML_32, "yaml", "description: Orders", hostile),
    );
    const next = parsed(expectByteFaithful(YAML_32, edit), "yaml");
    expect(next.schema[0]?.properties?.[2]).toEqual(
      termToOdcsProperty(term(hostile), "v3.2.0", { origin: ORIGIN }),
    );
    expect(next.schema[0]?.properties).toHaveLength(3);
  });
});

describe("insertColumnEdit refusals", () => {
  it.each([
    [
      "a flow sequence",
      "apiVersion: v3.2.0\nschema:\n  - name: o\n    properties: [{name: a}]\n",
      "name: o",
    ],
    [
      "a flow mapping",
      "apiVersion: v3.2.0\nschema:\n  - {name: o, properties: []}\n",
      "name: o",
    ],
  ])("refuses %s as flow-style", (_name, text, at) => {
    expect(insert(text, "yaml", at)).toEqual({ reason: "flow-style" });
  });

  it("refuses a buffer that does not parse", () => {
    expect(insert("apiVersion: [\n", "yaml", 0)).toEqual({
      reason: "not-parsed",
    });
    expect(insert('{"apiVersion": ', "json", 0)).toEqual({
      reason: "not-parsed",
    });
  });

  it("refuses when several schema objects exist and the cursor is outside them", () => {
    const text = `apiVersion: v3.2.0
id: x
schema:
  - name: a
  - name: b
`;
    expect(insert(text, "yaml", "id: x")).toEqual({ reason: "no-schema" });
  });

  it("refuses a document without a schema", () => {
    expect(insert("apiVersion: v3.2.0\nid: x\n", "yaml", 0)).toEqual({
      reason: "no-schema",
    });
  });
});

const BIND_YAML = `apiVersion: v3.2.0
schema:
  - name: customers
    properties:
      - name: cust_id
        logicalType: integer
      - name: email # contact
        logicalType: string
        authoritativeDefinitions:
          - type: businessDefinition
            url: https://wiki.example/email
        description: Their e-mail.
      - name: linked
        authoritativeDefinitions:
          - type: glossary
            url: https://h/api/v1/glossary/terms/0198aaaa-bbbb-7ccc-8ddd-eeeeeeeeeeee/versions/1
`;

function bind(text: string, language: "yaml" | "json", at: string | number) {
  const cursor = typeof at === "number" ? at : text.indexOf(at);
  if (cursor < 0) throw new Error(`no ${String(at)} in the buffer`);
  return bindColumnEdit(text, language, cursor, term(), { origin: ORIGIN });
}

type BindDoc = { schema: { properties: Record<string, unknown>[] }[] };

describe("bindColumnEdit", () => {
  const property = termToOdcsProperty(term(), "v3.2.0", { origin: ORIGIN });
  const link = property.authoritativeDefinitions?.[0];

  it("adds the missing term keys and the glossary link to a bare column (YAML)", () => {
    const edit = expectEdit(bind(BIND_YAML, "yaml", "cust_id"));
    const next = parse(expectByteFaithful(BIND_YAML, edit)) as BindDoc;
    const column = next.schema[0]?.properties[0];
    // The author's name and logical type stay; everything else comes from the term.
    expect(column).toEqual({
      ...property,
      name: "cust_id",
      logicalType: "integer",
    });
    expect(Object.keys(column ?? {})).toContain("authoritativeDefinitions");
  });

  it("appends the glossary link to existing links and keeps them (YAML)", () => {
    const edit = expectEdit(bind(BIND_YAML, "yaml", "name: email"));
    const next = expectByteFaithful(BIND_YAML, edit);
    const column = (parse(next) as BindDoc).schema[0]?.properties[1];
    expect(column?.authoritativeDefinitions).toEqual([
      { type: "businessDefinition", url: "https://wiki.example/email" },
      link,
    ]);
    expect(column?.description).toBe("Their e-mail.");
    expect(column?.logicalType).toBe("string");
    expect(column?.classification).toBe("internal");
    expect(next).toContain("- name: email # contact\n");
  });

  it("refuses a column that already has a binding, and a cursor outside every column", () => {
    expect(bind(BIND_YAML, "yaml", "name: linked")).toEqual({
      reason: "already-bound",
    });
    expect(bind(BIND_YAML, "yaml", "apiVersion")).toEqual({
      reason: "no-column",
    });
  });

  it("refuses a flow-style column or link list", () => {
    const flowColumn =
      "apiVersion: v3.2.0\nschema:\n  - name: o\n    properties:\n      - {name: a}\n";
    expect(bind(flowColumn, "yaml", "name: a")).toEqual({
      reason: "flow-style",
    });
    const flowLinks =
      "apiVersion: v3.2.0\nschema:\n  - name: o\n    properties:\n      - name: a\n        authoritativeDefinitions: [{url: x, type: y}]\n";
    expect(bind(flowLinks, "yaml", "name: a")).toEqual({
      reason: "flow-style",
    });
  });

  it("binds JSON columns, with and without existing links", () => {
    const text = JSON.stringify(parse(BIND_YAML), null, 2) + "\n";
    const bare = expectEdit(bind(text, "json", '"cust_id"'));
    const first = JSON.parse(applyTextEdit(text, bare)) as BindDoc;
    expect(first.schema[0]?.properties[0]).toEqual({
      ...property,
      name: "cust_id",
      logicalType: "integer",
    });
    expect(text.slice(0, bare.offset)).toBe(
      applyTextEdit(text, bare).slice(0, bare.offset),
    );
    const linked = expectEdit(bind(text, "json", '"email"'));
    const next = applyTextEdit(text, linked);
    // Outside the one edit, every byte is the original.
    expect(next.slice(0, linked.offset)).toBe(text.slice(0, linked.offset));
    expect(next.slice(linked.offset + linked.text.length)).toBe(
      text.slice(linked.offset + linked.length),
    );
    const column = (JSON.parse(next) as BindDoc).schema[0]?.properties[1];
    expect(column?.authoritativeDefinitions).toEqual([
      { type: "businessDefinition", url: "https://wiki.example/email" },
      link,
    ]);
    expect(column?.description).toBe("Their e-mail.");
    expect(bind(text, "json", '"linked"')).toEqual({ reason: "already-bound" });
  });

  it("writes the v3.1.0 shape when the buffer is v3.1.0", () => {
    const text = BIND_YAML.replace("v3.2.0", "v3.1.0");
    const edit = expectEdit(bind(text, "yaml", "cust_id"));
    const column = (parse(expectByteFaithful(text, edit)) as BindDoc).schema[0]
      ?.properties[0];
    expect(column).toHaveProperty("quality");
    expect(column).not.toHaveProperty("synonyms");
  });
});
