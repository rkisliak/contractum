// Term fixtures shared by the picker engine tests.
import type { OdcsTermSource } from "../odcs";

export const ORIGIN = "https://contractum.example";
export const TERM_ID = "0193a5b2-0000-7000-8000-000000000001";

export function term(overrides: Partial<OdcsTermSource> = {}): OdcsTermSource {
  return {
    term_id: TERM_ID,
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
