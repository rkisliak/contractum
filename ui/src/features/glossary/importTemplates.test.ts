// The import templates generated in the browser and the file helpers of the Import terms dialog:
// every term column in the API's order, one example row, no cell a spreadsheet would run as a
// formula, the media type sent for a file, and the term names read back by row number.
import { describe, expect, it } from "vitest";
import {
  csvTemplate,
  IMPORT_COLUMNS,
  importMediaType,
  jsonTemplate,
  parseCsv,
  rowNames,
  templateHref,
} from "./importTemplates";

const FORMULA_START = /^[=+\-@]/;

describe("csvTemplate", () => {
  it("has a header with every term column and one example row", () => {
    const rows = parseCsv(csvTemplate("ada"));
    expect(rows).toHaveLength(2);
    expect(rows[0]).toEqual([
      "name",
      "meaning",
      "synonyms",
      "examples",
      "logical_type",
      "format",
      "allowed_values",
      "unit",
      "classification",
      "pii",
      "owner",
      "related_terms",
    ]);
    expect(rows[0]).toEqual([...IMPORT_COLUMNS]);
    const example = Object.fromEntries(
      IMPORT_COLUMNS.map((column, index) => [column, rows[1]?.[index]]),
    );
    expect(example).toMatchObject({
      name: "Delivery weight",
      synonyms: "Parcel weight|Shipping weight",
      logical_type: "number",
      classification: "internal",
      pii: "no",
      owner: "ada",
    });
  });

  it("starts no cell with =, +, - or @", () => {
    for (const row of parseCsv(csvTemplate("ada")))
      for (const cell of row) expect(cell).not.toMatch(FORMULA_START);
  });

  it("never writes an owner a spreadsheet would read as a formula", () => {
    for (const owner of ["=cmd()", "+1", "-x", "@sum", "", "a\nb"]) {
      const example = parseCsv(csvTemplate(owner))[1] ?? [];
      const cell = example[IMPORT_COLUMNS.indexOf("owner")];
      expect(cell).toBe("your.username");
    }
  });

  it("quotes a cell with a comma so the row keeps its columns", () => {
    const text = csvTemplate("ada");
    expect(text).toContain('"decimal(6,2)"');
    expect(parseCsv(text)[1]).toHaveLength(IMPORT_COLUMNS.length);
  });
});

describe("jsonTemplate", () => {
  it("is an array with one object holding every key, lists as arrays and pii a boolean", () => {
    const parsed: unknown = JSON.parse(jsonTemplate("ada"));
    expect(Array.isArray(parsed)).toBe(true);
    const [row] = parsed as Record<string, unknown>[];
    expect(Object.keys(row ?? {})).toEqual([...IMPORT_COLUMNS]);
    expect(row).toMatchObject({
      synonyms: ["Parcel weight", "Shipping weight"],
      examples: ["2.5", "0.75"],
      allowed_values: [],
      related_terms: [],
      pii: false,
      owner: "ada",
    });
  });

  it("starts no value with =, +, - or @", () => {
    const [row] = JSON.parse(jsonTemplate("ada")) as Record<string, unknown>[];
    const values = Object.values(row ?? {}).flatMap((value) =>
      Array.isArray(value) ? (value as unknown[]) : [value],
    );
    for (const value of values)
      if (typeof value === "string") expect(value).not.toMatch(FORMULA_START);
  });
});

describe("templateHref", () => {
  it("is a data link with the media type and the encoded text", () => {
    const href = templateHref("a,b\n", "text/csv");
    expect(href).toBe("data:text/csv;charset=utf-8,a%2Cb%0A");
  });
});

describe("importMediaType", () => {
  it("sends .json files as JSON and everything else as CSV", () => {
    expect(importMediaType(new File(["[]"], "terms.JSON"))).toBe(
      "application/json",
    );
    expect(
      importMediaType(new File(["[]"], "terms", { type: "application/json" })),
    ).toBe("application/json");
    expect(importMediaType(new File(["a"], "terms.csv"))).toBe("text/csv");
    expect(importMediaType(new File(["a"], "terms.txt"))).toBe("text/csv");
  });
});

describe("parseCsv", () => {
  it("reads quoted cells, doubled quotes, CRLF and a missing last newline", () => {
    expect(parseCsv('a,"b, c","say ""hi"""\r\n1,2,3')).toEqual([
      ["a", "b, c", 'say "hi"'],
      ["1", "2", "3"],
    ]);
  });

  it("keeps a line break inside quotes", () => {
    expect(parseCsv('a,"line 1\nline 2"\n')).toEqual([["a", "line 1\nline 2"]]);
  });
});

describe("rowNames", () => {
  it("numbers CSV terms from 1, skipping the header and blank lines", () => {
    const text = "\uFEFF Name ,meaning\n\n,\nCustomer ID,x\n  Order total ,y\n";
    const names = rowNames(new TextEncoder().encode(text), "text/csv");
    expect([...names]).toEqual([
      [1, "Customer ID"],
      [2, "Order total"],
    ]);
  });

  it("finds the name column anywhere in the header", () => {
    const text = "meaning,NAME\nx,Customer ID\n";
    const names = rowNames(new TextEncoder().encode(text), "text/csv");
    expect(names.get(1)).toBe("Customer ID");
  });

  it("leaves a row without a name out", () => {
    const text = "name,meaning\n,x\nOrder total,y\n";
    const names = rowNames(new TextEncoder().encode(text), "text/csv");
    expect([...names]).toEqual([[2, "Order total"]]);
  });

  it("reads JSON names by position", () => {
    const text = JSON.stringify([{ name: "Customer ID" }, { name: 3 }, {}]);
    const names = rowNames(new TextEncoder().encode(text), "application/json");
    expect([...names]).toEqual([[1, "Customer ID"]]);
  });

  it("answers no names for a file it cannot read", () => {
    expect(
      rowNames(new TextEncoder().encode("{"), "application/json").size,
    ).toBe(0);
    expect(
      rowNames(new TextEncoder().encode('{"a":1}'), "application/json").size,
    ).toBe(0);
    expect(rowNames(new TextEncoder().encode(""), "text/csv").size).toBe(0);
  });
});

describe("parseCsv with a quote that never closes", () => {
  it("keeps the rest of the text as the cell", () => {
    expect(parseCsv('a,"b,c')).toEqual([["a", "b,c"]]);
  });
});
