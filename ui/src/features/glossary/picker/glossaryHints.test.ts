// Glossary hints (PICK-04, PICK-05, PICK-07): the capped term-matches request, look-alike
// warnings, binding-state warnings and drift per field on ODCS 3.1 and 3.2. Every hint is a
// warning or info row, never blocking.
import { describe, expect, it } from "vitest";
import { parseDocumentModel, type DocumentModel } from "./documentModel";
import {
  MAX_MATCH_COLUMNS,
  bindingFindings,
  cappedFindings,
  glossaryFindings,
  hintRequest,
  lookAlikeFindings,
  type BindingSpec,
  type MatchedTerm,
  type TermMatches,
} from "./glossaryHints";
import { MAX_TERM_BINDINGS } from "./termBindings";

const TERM = "0193a3f0-0000-7000-8000-000000000001";
const OTHER = "0193a3f0-0000-7000-8000-000000000002";
const FOLDER = "0193a3f0-0000-7000-8000-0000000000ff";
const url = (id: string, major = 1) =>
  `https://contractum.example/api/v1/glossary/terms/${id}/versions/${String(major)}`;

function model(
  text: string,
  language: "yaml" | "json" = "yaml",
): DocumentModel {
  const parsed = parseDocumentModel(text, language);
  if (!parsed) throw new Error("fixture does not parse");
  return parsed;
}

function yaml(apiVersion: string, columns: string[]): string {
  return [
    `apiVersion: ${apiVersion}`,
    "kind: DataContract",
    "id: urn:x",
    "schema:",
    "  - name: orders",
    "    properties:",
    ...columns,
    "",
  ].join("\n");
}

const matched = (overrides: Partial<MatchedTerm> = {}): MatchedTerm => ({
  id: TERM,
  name: "Customer ID",
  state: "approved",
  major: 1,
  matched_on: "abbreviation",
  logical_type: "string",
  classification: "internal",
  meaning_preview: "The number that identifies one customer.",
  ...overrides,
});

const spec = (overrides: Partial<BindingSpec> = {}): BindingSpec => ({
  term_id: TERM,
  major: 1,
  status: "resolved",
  name: "Customer ID",
  state: "approved",
  version: "1.2",
  meaning: "The number that identifies one customer.",
  logical_type: "string",
  format: "uuid",
  classification: "internal",
  allowed_values: ["A", "B"],
  unit: null,
  ...overrides,
});

describe("hintRequest", () => {
  it("sends the distinct unlinked names and the distinct bindings in document order", () => {
    const doc = model(
      yaml("v3.2.0", [
        "      - name: cust_id",
        "      - name: order_id",
        "      - name: cust_id",
        "      - name: buyer",
        "        authoritativeDefinitions:",
        `          - { type: glossary, url: "${url(TERM)}" }`,
        "      - name: seller",
        "        authoritativeDefinitions:",
        `          - { type: glossary, url: "${url(TERM)}" }`,
        `          - { type: glossary, url: "${url(OTHER, 2)}" }`,
      ]),
    );
    expect(hintRequest(doc, FOLDER)).toEqual({
      body: {
        folder_id: FOLDER,
        columns: ["cust_id", "order_id"],
        bindings: [
          { term_id: TERM, major: 1 },
          { term_id: OTHER, major: 2 },
        ],
      },
      columnsCapped: false,
      bindingsCapped: false,
    });
  });

  it("asks nothing for a draft without columns, and skips names the route refuses", () => {
    const empty =
      "apiVersion: v3.2.0\nschema:\n  - name: t\n    properties: []\n";
    expect(hintRequest(model(empty), FOLDER)).toBeNull();
    const doc = model(
      JSON.stringify({
        apiVersion: "v3.2.0",
        schema: [
          {
            name: "t",
            properties: [
              { name: "a\tb" },
              { name: "x".repeat(513) },
              { name: "" },
              { logicalType: "string" },
            ],
          },
        ],
      }),
      "json",
    );
    expect(hintRequest(doc, FOLDER)).toBeNull();
  });

  it("caps the column names and the bindings and says so in an info row", () => {
    const columns = Array.from(
      { length: MAX_MATCH_COLUMNS + 1 },
      (_, index) => ({ name: `c${String(index)}` }),
    );
    const bound = Array.from({ length: MAX_TERM_BINDINGS + 1 }, (_, index) => ({
      name: "b",
      authoritativeDefinitions: [
        { type: "glossary", url: url(TERM, index + 1) },
      ],
    }));
    const doc = model(
      JSON.stringify({
        apiVersion: "v3.2.0",
        schema: [{ name: "t", properties: [...columns, ...bound] }],
      }),
      "json",
    );
    const request = hintRequest(doc, FOLDER);
    expect(request?.body.columns).toHaveLength(MAX_MATCH_COLUMNS);
    expect(request?.body.bindings).toHaveLength(MAX_TERM_BINDINGS);
    expect(request?.columnsCapped).toBe(true);
    expect(request?.bindingsCapped).toBe(true);
    const rows = cappedFindings(request);
    expect(rows.map((row) => [row.group, row.source, row.pointer])).toEqual([
      ["info", "Glossary", null],
      ["info", "Glossary", null],
    ]);
    expect(rows[0]?.message).toContain("first 1000 column names");
    expect(rows[1]?.message).toContain("first 1000 term links");
    expect(cappedFindings(null)).toEqual([]);
  });
});

describe("lookAlikeFindings", () => {
  const doc = model(
    yaml("v3.2.0", [
      "      - name: cust_id",
      "      - name: order_id",
      "      - name: client",
      "        authoritativeDefinitions:",
      `          - { type: glossary, url: "${url(TERM)}" }`,
    ]),
  );

  it("warns once per unlinked matching column, naming the term and why it matches", () => {
    const matches: TermMatches = {
      columns: [
        { column: "cust_id", more: false, terms: [matched()] },
        // A linked column is never a look-alike, even when its name matches.
        { column: "client", more: false, terms: [matched()] },
      ],
      bindings: [],
    };
    const rows = lookAlikeFindings(doc, matches);
    expect(rows).toHaveLength(1);
    expect(rows[0]).toMatchObject({
      group: "warning",
      severity: "Warning",
      source: "Glossary",
      pointer: "/schema/0/properties/0/name",
    });
    expect(rows[0]?.message).toBe(
      "Column cust_id looks like the glossary term Customer ID: it equals the term's abbreviation. Link the column if it means the same.",
    );
  });

  it("marks a Proposed term and counts the other matches", () => {
    const rows = lookAlikeFindings(doc, {
      columns: [
        {
          column: "order_id",
          more: false,
          terms: [
            matched({
              name: "Order ID",
              state: "proposed",
              matched_on: "name",
            }),
            matched({ name: "Order number", matched_on: "synonym" }),
          ],
        },
      ],
      bindings: [],
    });
    expect(rows[0]?.message).toBe(
      "Column order_id looks like the glossary term Order ID (proposed, not approved yet): it equals the term's name. Link the column if it means the same. 1 other term match too.",
    );
    const more = lookAlikeFindings(doc, {
      columns: [{ column: "cust_id", more: true, terms: [matched()] }],
      bindings: [],
    });
    expect(more[0]?.message).toContain("More other terms match too.");
    expect(lookAlikeFindings(doc, undefined)).toEqual([]);
  });
});

describe("bindingFindings", () => {
  const bound = (apiVersion: string, extra: string[] = []) =>
    model(
      yaml(apiVersion, [
        "      - name: customer_id",
        ...extra,
        "        authoritativeDefinitions:",
        `          - { type: glossary, url: "${url(TERM)}" }`,
      ]),
    );

  it("warns for Proposed and deprecated terms", () => {
    const doc = bound("v3.2.0");
    const proposed = bindingFindings(doc, [spec({ state: "proposed" })]);
    expect(proposed).toHaveLength(1);
    expect(proposed[0]).toMatchObject({
      group: "warning",
      pointer: "/schema/0/properties/0/name",
    });
    expect(proposed[0]?.message).toContain(
      "linked to Customer ID, which is not approved yet",
    );
    const deprecated = bindingFindings(doc, [spec({ state: "deprecated" })]);
    expect(deprecated[0]?.message).toContain("which is deprecated");
    expect(bindingFindings(doc, [spec()])).toEqual([]);
  });

  it("names no term for a link that is not available, and only the name outside the chain", () => {
    const doc = bound("v3.2.0");
    const hidden = bindingFindings(doc, [
      spec({
        status: "not_available",
        name: null,
        state: null,
        version: null,
        meaning: null,
        logical_type: null,
        format: null,
        classification: null,
        allowed_values: null,
      }),
    ]);
    expect(hidden.map((row) => row.message)).toEqual([
      "Column customer_id is linked to a glossary term that is not available to you.",
    ]);
    const outside = bindingFindings(doc, [
      spec({
        status: "outside_chain",
        state: null,
        version: null,
        meaning: null,
        logical_type: "number",
        format: null,
        classification: null,
        allowed_values: null,
      }),
    ]);
    expect(outside.map((row) => row.message)).toEqual([
      "Column customer_id is linked to Customer ID, which is outside this contract's folder and the folders above it.",
    ]);
    // A binding the answer does not hold yet gives nothing.
    expect(bindingFindings(doc, [spec({ term_id: OTHER })])).toEqual([]);
  });

  it("flags each drifted field on ODCS 3.2 at the field", () => {
    const doc = bound("v3.2.0", [
      "        logicalType: number",
      "        logicalTypeOptions:",
      "          format: int64",
      "        classification: restricted",
      "        enum:",
      "          - value: A",
      "          - value: C",
    ]);
    const rows = bindingFindings(doc, [spec()]);
    expect(rows.map((row) => row.pointer)).toEqual([
      "/schema/0/properties/0/logicalType",
      "/schema/0/properties/0/logicalTypeOptions/format",
      "/schema/0/properties/0/classification",
      "/schema/0/properties/0/enum",
    ]);
    expect(rows.every((row) => row.group === "warning")).toBe(true);
    expect(rows[0]?.message).toBe(
      "Column customer_id has logicalType number, but the linked term Customer ID (version 1.2) says string.",
    );
    expect(rows[3]?.message).toBe(
      "Column customer_id has allowed values A, C, but the linked term Customer ID (version 1.2) says A, B.",
    );
  });

  it("flags drifted allowed values on ODCS 3.1 at the invalidValues check", () => {
    const doc = bound("v3.1.0", [
      "        quality:",
      "          - metric: rowCount",
      "          - metric: invalidValues",
      "            arguments:",
      "              validValues: [B]",
    ]);
    const rows = bindingFindings(doc, [spec()]);
    expect(rows.map((row) => row.pointer)).toEqual([
      "/schema/0/properties/0/quality/1",
    ]);
  });

  it("does not count a missing field, case or value order as drift", () => {
    const doc = bound("v3.2.0", [
      "        logicalType: STRING",
      "        classification: Internal",
      "        enum:",
      "          - value: B",
      "          - value: A",
    ]);
    expect(bindingFindings(doc, [spec()])).toEqual([]);
    expect(bindingFindings(bound("v3.1.0"), [spec()])).toEqual([]);
  });
});

describe("glossaryFindings", () => {
  it("lists look-alikes, then bindings, then the capped rows", () => {
    const doc = model(
      yaml("v3.2.0", [
        "      - name: cust_id",
        "      - name: customer_id",
        "        authoritativeDefinitions:",
        `          - { type: glossary, url: "${url(TERM)}" }`,
      ]),
    );
    const request = hintRequest(doc, FOLDER);
    const rows = glossaryFindings(doc, request, {
      columns: [{ column: "cust_id", more: false, terms: [matched()] }],
      bindings: [spec({ state: "proposed" })],
    });
    expect(rows.map((row) => row.id)).toEqual([
      "glossary-look-alike-/schema/0/properties/0",
      `glossary-proposed-/schema/0/properties/1-${TERM}/1`,
    ]);
    expect(glossaryFindings(doc, request, undefined)).toEqual([]);
  });
});
