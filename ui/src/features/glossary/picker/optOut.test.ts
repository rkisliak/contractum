// The opt-out marker is one byte-faithful insertion: cutting the inserted text out of the result
// gives the original bytes, and the result parses to the old document plus exactly the marker.
import { parse } from "yaml";
import { describe, expect, it } from "vitest";
import type { UnifiedFinding } from "@/features/contracts/report";
import { applyTextEdit, isEditRefusal, type TextEdit } from "./columnEdit";
import {
  OPT_OUT_PROPERTY,
  OPT_OUT_VALUE,
  offersOptOut,
  optOutEdit,
  withoutDuplicateHints,
} from "./optOut";

const MARKER = {
  property: OPT_OUT_PROPERTY,
  value: OPT_OUT_VALUE,
  description: "Internal surrogate key",
};

function faithful(original: string, edit: TextEdit | { reason: string }) {
  if (isEditRefusal(edit as TextEdit)) throw new Error("refused");
  const found = edit as TextEdit;
  expect(found).toHaveLength(0);
  const next = applyTextEdit(original, found);
  expect(
    next.slice(0, found.offset) + next.slice(found.offset + found.text.length),
  ).toBe(original);
  return next;
}

type Doc = {
  schema: {
    properties: {
      customProperties?: unknown[];
      properties?: { customProperties?: unknown[] }[];
    }[];
  }[];
};

const YAML = `apiVersion: v3.1.0
kind: DataContract
id: orders
schema:
  - name: orders
    properties:
      - name: order_id
        logicalType: string # the key
      - name: amount
        logicalType: number
        customProperties:
          - property: unit
            value: EUR
      - name: customer
        logicalType: object
        properties:
          - name: id
            logicalType: string
`;

const JSON_DOC = `{
  "apiVersion": "v3.2.0",
  "kind": "DataContract",
  "id": "orders",
  "schema": [
    {
      "name": "orders",
      "properties": [
        { "name": "order_id", "logicalType": "string" },
        {
          "name": "amount",
          "customProperties": [{ "property": "unit", "value": "EUR" }]
        },
        {
          "name": "customer",
          "properties": [{ "name": "id" }]
        }
      ]
    }
  ]
}
`;

describe("optOutEdit on YAML", () => {
  it("adds customProperties to a top-level column without one", () => {
    const next = faithful(
      YAML,
      optOutEdit(
        YAML,
        "yaml",
        "/schema/0/properties/0",
        " Internal surrogate key ",
      ),
    );
    const doc = parse(next) as Doc;
    expect(doc.schema[0]?.properties[0]?.customProperties).toEqual([MARKER]);
    expect(next).toContain("logicalType: string # the key\n");
  });

  it("appends to an existing customProperties list", () => {
    const next = faithful(
      YAML,
      optOutEdit(
        YAML,
        "yaml",
        "/schema/0/properties/1",
        "Internal surrogate key",
      ),
    );
    const doc = parse(next) as Doc;
    expect(doc.schema[0]?.properties[1]?.customProperties).toEqual([
      { property: "unit", value: "EUR" },
      MARKER,
    ]);
  });

  it("marks a nested column", () => {
    const pointer = "/schema/0/properties/2/properties/0";
    const next = faithful(
      YAML,
      optOutEdit(YAML, "yaml", pointer, "Internal surrogate key"),
    );
    const doc = parse(next) as Doc;
    expect(
      doc.schema[0]?.properties[2]?.properties?.[0]?.customProperties,
    ).toEqual([MARKER]);
  });

  it("refuses a pointer that names no column", () => {
    expect(optOutEdit(YAML, "yaml", "/schema/0/properties/9", "x")).toEqual({
      reason: "no-column",
    });
  });
});

describe("optOutEdit on JSON", () => {
  it("adds customProperties to a top-level column without one", () => {
    const next = faithful(
      JSON_DOC,
      optOutEdit(
        JSON_DOC,
        "json",
        "/schema/0/properties/0",
        "Internal surrogate key",
      ),
    );
    const doc = JSON.parse(next) as Doc;
    expect(doc.schema[0]?.properties[0]?.customProperties).toEqual([MARKER]);
  });

  it("appends to an existing list and marks a nested column", () => {
    const appended = faithful(
      JSON_DOC,
      optOutEdit(
        JSON_DOC,
        "json",
        "/schema/0/properties/1",
        "Internal surrogate key",
      ),
    );
    expect(
      (JSON.parse(appended) as Doc).schema[0]?.properties[1]?.customProperties,
    ).toEqual([{ property: "unit", value: "EUR" }, MARKER]);
    const nested = faithful(
      JSON_DOC,
      optOutEdit(
        JSON_DOC,
        "json",
        "/schema/0/properties/2/properties/0",
        "Internal surrogate key",
      ),
    );
    expect(
      (JSON.parse(nested) as Doc).schema[0]?.properties[2]?.properties?.[0]
        ?.customProperties,
    ).toEqual([MARKER]);
  });
});

function finding(over: Partial<UnifiedFinding>): UnifiedFinding {
  return {
    id: "f-0",
    group: "warning",
    severity: "Warning",
    source: "Platform check",
    ruleKey: "glossary-binding-suggested",
    message: "Bind this column",
    pointer: "/schema/0/properties/0",
    mode: null,
    paused: false,
    ...over,
  };
}

describe("which findings offer the opt-out", () => {
  it("offers it only on the required and suggested findings with a column", () => {
    expect(offersOptOut(finding({}))).toBe(true);
    expect(
      offersOptOut(finding({ ruleKey: "glossary-binding-required" })),
    ).toBe(true);
    expect(offersOptOut(finding({ ruleKey: "glossary-binding-optout" }))).toBe(
      false,
    );
    expect(offersOptOut(finding({ pointer: null }))).toBe(false);
  });

  it("drops a local look-alike hint the server already names", () => {
    const hint = finding({
      id: "glossary-look-alike-/schema/0/properties/0",
      ruleKey: null,
      pointer: "/schema/0/properties/0/name",
    });
    const other = finding({
      id: "glossary-look-alike-/schema/0/properties/1",
      ruleKey: null,
      pointer: "/schema/0/properties/1/name",
    });
    expect(withoutDuplicateHints([hint, other], [finding({})])).toEqual([
      other,
    ]);
    expect(withoutDuplicateHints([hint], [])).toEqual([hint]);
  });
});

describe("withoutDuplicateHints without a column to name", () => {
  it("keeps every hint when the server findings name no column", () => {
    const hint = {
      id: "glossary-look-alike-/schema/0/properties/0",
      pointer: "/schema/0/properties/0/name",
    } as UnifiedFinding;
    const finding = {
      ruleKey: "glossary-binding-required",
      pointer: null,
    } as UnifiedFinding;
    expect(withoutDuplicateHints([hint], [finding])).toEqual([hint]);
  });
});
