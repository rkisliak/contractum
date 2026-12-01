// The schema model the picker reads: columns with pointers, ranges, inline spec and bindings, for
// YAML and JSON, nested properties and items included.
import { parse } from "yaml";
import { describe, expect, it } from "vitest";
import {
  columnAt,
  insertTargetAt,
  parseDocumentModel,
  type DocumentModel,
} from "./documentModel";
import { TERM_ID } from "./testTerms";

const BINDING = `https://contractum.example/api/v1/glossary/terms/${TERM_ID.toUpperCase()}/versions/2`;

const YAML = `apiVersion: v3.2.0
schema:
  - name: orders
    properties:
      - name: status
        logicalType: string
        logicalTypeOptions:
          format: code
        classification: internal
        enum:
          - value: open
          - value: closed
        customProperties:
          - property: unit
            value: none
        authoritativeDefinitions:
          - type: businessDefinition
            url: https://wiki.example/status
          - type: glossary
            url: ${BINDING}
      - name: lines
        logicalType: array
        items:
          logicalType: object
          properties:
            - name: sku
              logicalType: string
`;

function models(): [string, DocumentModel][] {
  const yaml = parseDocumentModel(YAML, "yaml");
  const json = parseDocumentModel(JSON.stringify(parse(YAML), null, 2), "json");
  if (!yaml || !json) throw new Error("the fixture must parse");
  return [
    ["yaml", yaml],
    ["json", json],
  ];
}

describe("parseDocumentModel", () => {
  it.each(models())("reports every column with its spec (%s)", (_l, model) => {
    expect(model.apiVersion).toBe("v3.2.0");
    expect(model.schemaObjects.map((object) => object.name)).toEqual([
      "orders",
    ]);
    expect(model.columns.map((column) => column.pointer)).toEqual([
      "/schema/0/properties/0",
      "/schema/0/properties/1",
      "/schema/0/properties/1/items",
      "/schema/0/properties/1/items/properties/0",
    ]);
    const [status, lines, items, sku] = model.columns;
    expect(status).toMatchObject({
      name: "status",
      logicalType: "string",
      format: "code",
      classification: "internal",
      allowedValues: ["open", "closed"],
      unit: "none",
      bindings: [{ termId: TERM_ID, major: 2 }],
      parent: "/schema/0",
      index: 0,
    });
    expect(lines?.bindings).toEqual([]);
    expect(items).toMatchObject({ name: null, parent: null, index: -1 });
    expect(sku).toMatchObject({
      name: "sku",
      parent: "/schema/0/properties/1/items",
    });
    // A column's range covers its own source text.
    const text = model.text;
    expect(text.slice(status?.range.start, status?.range.end)).toContain(
      "status",
    );
  });

  it("reads 3.1 allowed values from the invalidValues check", () => {
    const text = `apiVersion: v3.1.0
schema:
  - name: o
    properties:
      - name: c
        quality:
          - metric: rowCount
          - metric: invalidValues
            arguments:
              validValues: [a, 1]
`;
    const model = parseDocumentModel(text, "yaml");
    expect(model?.apiVersion).toBe("v3.1.0");
    expect(model?.columns[0]?.allowedValues).toEqual(["a", "1"]);
  });

  it("gives null for a buffer that does not parse or is not a mapping", () => {
    expect(parseDocumentModel("a: [", "yaml")).toBeNull();
    expect(parseDocumentModel("- a", "yaml")).toBeNull();
    expect(parseDocumentModel("{", "json")).toBeNull();
    expect(parseDocumentModel("[]", "json")).toBeNull();
  });

  it("gives no apiVersion for an unknown one and no schema for a missing list", () => {
    const model = parseDocumentModel("apiVersion: v9\nschema: x\n", "yaml");
    expect(model?.apiVersion).toBeNull();
    expect(model?.schemaObjects).toEqual([]);
  });
});

describe("columnAt and insertTargetAt", () => {
  it.each(models())("find the column under the cursor (%s)", (_l, model) => {
    const at = model.text.indexOf("sku");
    expect(columnAt(model, at)?.name).toBe("sku");
    expect(insertTargetAt(model, at)).toMatchObject({
      holder: { pointer: "/schema/0/properties/1/items" },
      index: 1,
    });
    expect(columnAt(model, 0)).toBeNull();
    // Outside every column, the only schema object takes the column at its end.
    expect(insertTargetAt(model, 0)).toMatchObject({
      holder: { pointer: "/schema/0" },
      index: 2,
    });
  });
});
