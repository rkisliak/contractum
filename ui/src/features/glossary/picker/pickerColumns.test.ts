// The field picker's column per ODCS version is pinned to a shared golden. The Python side
// (shared/dc-odcs/tests/golden/picker_columns.json) validates the same properties against the
// vendored ODCS schemas and the binding extractor. pickerColumns.golden.json is its byte-identical
// copy (tests/repo/test_picker_golden_sync.py), so the UI mapping and the server cannot drift.
import { describe, expect, it } from "vitest";
import {
  ODCS_API_VERSIONS,
  termToOdcsProperty,
  type OdcsApiVersion,
  type OdcsTermSource,
} from "../odcs";
// The raw text, parsed here, keeps the key order of the golden file.
import goldenText from "./pickerColumns.golden.json?raw";

type GoldenRow = {
  name: string;
  term: OdcsTermSource;
  origin: string;
  expected: Record<OdcsApiVersion, Record<string, unknown>>;
};

const ROWS = JSON.parse(goldenText) as GoldenRow[];

/** Every key path in document order, so a difference in key order fails too. */
function keyPaths(value: unknown, path = ""): string[] {
  if (Array.isArray(value))
    return value.flatMap((item, index) =>
      keyPaths(item, `${path}[${String(index)}]`),
    );
  if (value !== null && typeof value === "object")
    return Object.entries(value).flatMap(([key, item]) => [
      `${path}.${key}`,
      ...keyPaths(item, `${path}.${key}`),
    ]);
  return [];
}

describe("picker column golden", () => {
  it("covers both ODCS versions in every row", () => {
    expect(ROWS.length).toBeGreaterThanOrEqual(4);
    for (const row of ROWS)
      expect(Object.keys(row.expected).sort()).toEqual([...ODCS_API_VERSIONS]);
  });

  describe.each(ROWS.map((row) => [row.name, row] as const))(
    "%s",
    (_name, row) => {
      it.each(ODCS_API_VERSIONS.map((version) => [version]))(
        "termToOdcsProperty writes the golden property for %s",
        (version) => {
          const property = termToOdcsProperty(row.term, version, {
            origin: row.origin,
          });
          const expected = row.expected[version];
          expect(property).toEqual(expected);
          expect(keyPaths(property)).toEqual(keyPaths(expected));
        },
      );
    },
  );
});
