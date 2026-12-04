// The glossary's wording and file helpers at their edges: unknown future values read as words,
// missing parts are left out of a sentence, and an unreadable file yields no names.
import { describe, expect, it } from "vitest";
import {
  formatDay,
  glossaryCopy,
  historyActionLabel,
  termFieldLabel,
  breakingReasons,
  classificationLabel,
  termStateLabel,
} from "./copy";
import {
  csvTemplate,
  IMPORT_COLUMNS,
  importMediaType,
  jsonTemplate,
  parseCsv,
  rowNames,
} from "./importTemplates";
import { meaningCopy } from "./meaningCopy";
import { snakeCaseColumnName, termToOdcsProperty } from "./odcs";

const bytes = (text: string) => new TextEncoder().encode(text);

describe("glossary wording", () => {
  it("names similar terms and a taken name", () => {
    const form = glossaryCopy.form;
    expect(form.similarReason.same_name("acme")).toBe("Same name in acme");
    expect(form.similarReason.synonym_of("Client")).toBe("Synonym of Client");
    expect(form.errors.tooLong(5)).toBe("Use at most 5 characters.");
    expect(form.changeHint("minor", "1.1", null)).toBe(
      "Expected: minor change, new version 1.1.",
    );
    expect(glossaryCopy.home.rejectedNoReason("Order", "1.1")).toBe(
      "Order 1.1 was rejected.",
    );
  });

  it("words a lowered classification and a lowered PII flag", () => {
    const text = glossaryCopy.review.downgradeChange;
    expect(text("Confidential", "Internal", true)).toBe(
      "From Confidential to Internal, and PII from yes to no.",
    );
    expect(text(null, null, true)).toBe("PII from yes to no.");
    expect(text("Confidential", null, false)).toBe(".");
    expect(glossaryCopy.review.computedBreaking(null)).toBe("Breaking change");
  });

  it("counts one term and several", () => {
    const copy = glossaryCopy.importTerms;
    expect(copy.importAction(1)).toBe("Import 1 term");
    expect(copy.importAction(2)).toBe("Import 2 terms");
    expect(copy.imported(1)).toBe("1 term imported as proposals");
    expect(copy.imported(3)).toBe("3 terms imported as proposals");
  });

  it("reads unknown values in words, never as raw ids", () => {
    expect(termFieldLabel("owner_id")).toBe("Owner");
    expect(termFieldLabel("steward_group")).toBe("Steward group");
    expect(historyActionLabel("glossary_term.renamed_twice")).toBe(
      "Renamed twice",
    );
    expect(formatDay("soon")).toBe("soon");
    expect(classificationLabel("top_secret")).toBe("Top secret");
    expect(termStateLabel("on_hold")).toBe("On hold");
    expect(breakingReasons(["unknown"])).toBeNull();
    expect(meaningCopy.chips.state("withdrawn")).toBe("withdrawn");
    expect(meaningCopy.chips.state("superseded")).toBe("Superseded");
    expect(meaningCopy.usage.column(null, 2)).toBe("unnamed column (v2)");
  });
});

describe("import file helpers at the edges", () => {
  it("falls back to the placeholder owner when none is given", () => {
    const at = IMPORT_COLUMNS.indexOf("owner");
    expect(parseCsv(csvTemplate())[1]?.[at]).toBe("your.username");
    expect(parseCsv(csvTemplate(null))[1]?.[at]).toBe("your.username");
    expect(jsonTemplate()).toContain("your.username");
  });

  it("takes the media type from the browser type when the name does not tell", () => {
    expect(
      importMediaType(new File([], "terms", { type: "application/json" })),
    ).toBe("application/json");
  });

  it("keeps a trailing empty cell", () => {
    expect(parseCsv("a,")).toEqual([["a", ""]]);
  });

  it("names no row of a CSV without a name column, or of a short row", () => {
    expect(rowNames(bytes("title\nOrder\n"), "text/csv")).toEqual(new Map());
    expect(
      rowNames(bytes("meaning,name\nonly\nm,Order\n"), "text/csv"),
    ).toEqual(new Map([[2, "Order"]]));
  });

  it("names only the JSON rows that carry a name", () => {
    expect(rowNames(bytes("{"), "application/json")).toEqual(new Map());
    expect(rowNames(bytes('{"name":"x"}'), "application/json")).toEqual(
      new Map(),
    );
    expect(
      rowNames(
        bytes('[null, 3, {"name": 4}, {"name": " "}, {"name": " Order "}]'),
        "application/json",
      ),
    ).toEqual(new Map([[5, "Order"]]));
  });
});

describe("ODCS mapping of a term with nothing but a name", () => {
  it("names an unnameable column 'column' and leaves the empty keys out", () => {
    expect(snakeCaseColumnName("—")).toBe("column");
    const property = termToOdcsProperty(
      {
        term_id: null,
        major: null,
        name: "Order",
        meaning: "",
        logical_type: "",
        format: null,
        unit: undefined,
        classification: "",
      },
      "v3.2.0",
      {},
    );
    expect(Object.keys(property)).toEqual(["name", "authoritativeDefinitions"]);
    expect(property.authoritativeDefinitions?.[0]?.url).toBe(
      `${window.location.origin}/api/v1/glossary/terms/<assigned on submit>/versions/1`,
    );
  });
});
