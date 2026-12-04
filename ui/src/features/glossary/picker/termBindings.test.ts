// The UI binding rule agrees with dc_odcs row by row: termBindings.golden.json is a byte copy of
// shared/dc-odcs/tests/golden/term_bindings.json (tests/repo/test_term_binding_corpus_sync.py).
import { describe, expect, it } from "vitest";
import corpus from "./termBindings.golden.json";
import {
  MAX_BINDING_URL_CHARS,
  parseTermBindingUrl,
  TERM_BINDING_PATH,
} from "./termBindings";

type Row = {
  url: string;
  binding: { term_id: string; major: number } | null;
  why: string;
};

describe("parseTermBindingUrl", () => {
  it.each((corpus as Row[]).map((row) => [row.why, row] as const))(
    "matches dc_odcs: %s",
    (_why, row) => {
      expect(parseTermBindingUrl(row.url)).toEqual(
        row.binding === null
          ? null
          : { termId: row.binding.term_id, major: row.binding.major },
      );
    },
  );

  it("refuses a trailing line break and an over-long URL", () => {
    const url = `https://h${TERM_BINDING_PATH}0198aaaa-bbbb-7ccc-8ddd-eeeeeeeeeeee/versions/1`;
    expect(parseTermBindingUrl(url)).not.toBeNull();
    expect(parseTermBindingUrl(`${url}\n`)).toBeNull();
    const padded = `https://${"h".repeat(MAX_BINDING_URL_CHARS)}${TERM_BINDING_PATH}0198aaaa-bbbb-7ccc-8ddd-eeeeeeeeeeee/versions/1`;
    expect(parseTermBindingUrl(padded)).toBeNull();
  });
});
