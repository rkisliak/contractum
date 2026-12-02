// The shared ODCS column mapping: one function turns a term into the property a contract would
// carry, for ODCS 3.1.0 and 3.2.0, and the preview serialises it as YAML.
import { parse } from "yaml";
import { describe, expect, it } from "vitest";
import {
  ODCS_COLUMN_COMMENT,
  odcsPropertyYaml,
  UNSAVED_TERM_ID,
  snakeCaseColumnName,
  termToOdcsProperty,
  type OdcsTermSource,
} from "./odcs";

const ORIGIN = "https://contractum.example";

function source(overrides: Partial<OdcsTermSource> = {}): OdcsTermSource {
  return {
    term_id: "0193a5b2-0000-7000-8000-000000000001",
    major: 2,
    name: "Customer ID",
    meaning: "The number that identifies one customer across systems.",
    logical_type: "string",
    format: "uuid",
    classification: "internal",
    examples: ["C-000123"],
    allowed_values: ["A", "B"],
    synonyms: ["Client"],
    unit: "EUR",
    ...overrides,
  };
}

describe("snakeCaseColumnName", () => {
  it.each([
    ["Customer ID", "customer_id"],
    ["customerId", "customer_id"],
    ["HTTPServer name", "http_server_name"],
    ["  Net -- amount (EUR) ", "net_amount_eur"],
    ["Café crème", "cafe_creme"],
    ["2FA enabled", "_2fa_enabled"],
    ["€€€", "column"],
  ])("turns %j into %j", (name, column) => {
    expect(snakeCaseColumnName(name)).toBe(column);
  });
});

describe("termToOdcsProperty on ODCS 3.2.0", () => {
  it("leaves out the type, meaning and classification while they are empty", () => {
    const empty = termToOdcsProperty(
      source({ logical_type: "", meaning: " ", classification: "" }),
      "v3.2.0",
      { origin: ORIGIN },
    );
    expect(empty).not.toHaveProperty("logicalType");
    expect(empty).not.toHaveProperty("description");
    expect(empty).not.toHaveProperty("classification");
  });

  const property = termToOdcsProperty(source(), "v3.2.0", { origin: ORIGIN });

  it("writes allowed values as enum, synonyms as objects and the unit with the vendor", () => {
    expect(property.enum).toEqual([{ value: "A" }, { value: "B" }]);
    expect(property.synonyms).toEqual([{ synonym: "Client" }]);
    expect(property.customProperties).toEqual([
      { property: "unit", value: "EUR", vendor: "contractum" },
    ]);
    expect(property).not.toHaveProperty("quality");
  });

  it("carries the column name, type, format, meaning, level, examples and the glossary link", () => {
    expect(property).toMatchObject({
      name: "customer_id",
      logicalType: "string",
      logicalTypeOptions: { format: "uuid" },
      description: "The number that identifies one customer across systems.",
      classification: "internal",
      examples: ["C-000123"],
      authoritativeDefinitions: [
        {
          type: "glossary",
          url: `${ORIGIN}/api/v1/glossary/terms/0193a5b2-0000-7000-8000-000000000001/versions/2`,
          description: "Customer ID",
        },
      ],
    });
  });

  it("never writes a physical type, a physical name or the PII flag", () => {
    const keys = Object.keys(property);
    expect(keys).not.toContain("physicalType");
    expect(keys).not.toContain("physicalName");
    expect(JSON.stringify(property)).not.toMatch(/pii/i);
  });
});

describe("termToOdcsProperty on ODCS 3.1.0", () => {
  const property = termToOdcsProperty(source(), "v3.1.0", { origin: ORIGIN });

  it("writes allowed values as an invalidValues check and leaves out synonyms and enum", () => {
    expect(property.quality).toEqual([
      {
        metric: "invalidValues",
        arguments: { validValues: ["A", "B"] },
        mustBe: 0,
      },
    ]);
    expect(property).not.toHaveProperty("enum");
    expect(property).not.toHaveProperty("synonyms");
    expect(property.customProperties).toEqual([
      { property: "unit", value: "EUR" },
    ]);
  });

  it("keeps the shared fields of 3.2.0", () => {
    expect(property).toMatchObject({
      name: "customer_id",
      logicalType: "string",
      logicalTypeOptions: { format: "uuid" },
      description: "The number that identifies one customer across systems.",
      classification: "internal",
      examples: ["C-000123"],
      authoritativeDefinitions: [
        {
          type: "glossary",
          url: `${ORIGIN}/api/v1/glossary/terms/0193a5b2-0000-7000-8000-000000000001/versions/2`,
          description: "Customer ID",
        },
      ],
    });
  });
});

describe("termToOdcsProperty leaves out what a term does not set", () => {
  it("omits format, examples, allowed values, synonyms and unit when they are empty", () => {
    for (const apiVersion of ["v3.1.0", "v3.2.0"] as const) {
      const property = termToOdcsProperty(
        source({
          format: null,
          examples: [],
          allowed_values: [],
          synonyms: [],
          unit: null,
        }),
        apiVersion,
        { origin: ORIGIN },
      );
      expect(Object.keys(property)).toEqual([
        "name",
        "logicalType",
        "description",
        "classification",
        "authoritativeDefinitions",
      ]);
    }
  });

  it("omits the format for a type whose ODCS options have no format", () => {
    const property = termToOdcsProperty(
      source({ logical_type: "boolean", format: "yes-no" }),
      "v3.2.0",
      { origin: ORIGIN },
    );
    expect(property).not.toHaveProperty("logicalTypeOptions");
  });

  it("links a term that is not saved yet to the placeholder id and version 1", () => {
    const property = termToOdcsProperty(
      source({ term_id: null, major: null }),
      "v3.2.0",
      { origin: ORIGIN },
    );
    expect(property.authoritativeDefinitions).toEqual([
      {
        type: "glossary",
        url: `${ORIGIN}/api/v1/glossary/terms/${UNSAVED_TERM_ID}/versions/1`,
        description: "Customer ID",
      },
    ]);
  });

  it("builds the link on the page origin by default", () => {
    const property = termToOdcsProperty(source(), "v3.2.0");
    expect(property.authoritativeDefinitions?.[0]?.url).toBe(
      `${window.location.origin}/api/v1/glossary/terms/0193a5b2-0000-7000-8000-000000000001/versions/2`,
    );
  });
});

describe("odcsPropertyYaml", () => {
  it("writes one properties list item with the comment on the column name", () => {
    const property = termToOdcsProperty(source(), "v3.2.0", { origin: ORIGIN });
    const text = odcsPropertyYaml(property);
    expect(text.split("\n")[0]).toBe(
      `- name: customer_id ${ODCS_COLUMN_COMMENT}`,
    );
    expect(ODCS_COLUMN_COMMENT).toBe("# the contract author names the column");
    expect(parse(text)).toEqual([property]);
  });

  it("keeps markup-like text as data", () => {
    const property = termToOdcsProperty(
      source({ meaning: "<script>alert(1)</script>: yes # no" }),
      "v3.2.0",
      { origin: ORIGIN },
    );
    const parsed = parse(odcsPropertyYaml(property)) as {
      description: string;
    }[];
    expect(parsed[0]?.description).toBe("<script>alert(1)</script>: yes # no");
  });
});
