// The editor assist for the glossary (PICK-03, D-03): suggestions only inside a column's `name`
// value with at least two typed characters, the snake_case insert over the typed prefix, the pick
// on accept, and hover from the cached term-matches answer (no request).
import { describe, expect, it, vi } from "vitest";
import type { GlossaryTermListItem } from "@/api/types";
import { termListItemFixture } from "@/test/glossary-fixtures";
import { parseDocumentModel } from "./documentModel";
import { columnNameAt, createGlossaryAssist } from "./glossaryAssist";
import type { BindingSpec, TermMatches } from "./glossaryHints";

const TERM = "0193a3f0-0000-7000-8000-000000000001";
const URL = `https://contractum.example/api/v1/glossary/terms/${TERM}/versions/1`;

const YAML = [
  "apiVersion: v3.2.0",
  "kind: DataContract",
  "id: urn:x",
  "schema:",
  "  - name: orders",
  "    properties:",
  "      - name: cu",
  "        logicalType: string",
  "      - name: customer_id",
  "        authoritativeDefinitions:",
  `          - { type: glossary, url: "${URL}" }`,
  "      - name: 'cust_id'",
  "",
].join("\n");

const JSON_DOC = JSON.stringify(
  {
    apiVersion: "v3.1.0",
    schema: [{ name: "orders", properties: [{ name: "cust" }] }],
  },
  null,
  2,
);

const spec = (overrides: Partial<BindingSpec> = {}): BindingSpec => ({
  term_id: TERM,
  major: 1,
  status: "resolved",
  name: "Customer ID",
  state: "approved",
  version: "1.2",
  meaning: "The number that identifies one customer.",
  logical_type: "string",
  format: null,
  classification: "internal",
  allowed_values: null,
  unit: null,
  ...overrides,
});

const answer = (bindings: BindingSpec[] = [spec()]): TermMatches => ({
  columns: [
    {
      column: "cust_id",
      more: false,
      terms: [
        {
          id: TERM,
          name: "Customer ID",
          state: "proposed",
          major: 1,
          matched_on: "abbreviation",
          logical_type: "string",
          classification: "internal",
          meaning_preview: "The number that identifies one customer.",
        },
      ],
    },
  ],
  bindings,
});

function setup(
  matches: TermMatches | undefined = answer(),
  terms: GlossaryTermListItem[] = [termListItemFixture()],
) {
  const fetchTerms = vi.fn(() => Promise.resolve(terms));
  const onPick = vi.fn();
  const assist = createGlossaryAssist({
    getModel: (text) =>
      parseDocumentModel(
        text,
        text.trimStart().startsWith("{") ? "json" : "yaml",
      ),
    getMatches: () => matches,
    fetchTerms,
    onPick,
  });
  return { assist, fetchTerms, onPick };
}

describe("suggest", () => {
  it("searches the typed prefix of a YAML column name and replaces only the prefix", async () => {
    const { assist, fetchTerms, onPick } = setup();
    const start = YAML.indexOf("name: cu\n") + "name: ".length;
    const items = await assist.suggest(YAML, start + 2);
    expect(fetchTerms).toHaveBeenCalledWith("cu");
    expect(items).toHaveLength(1);
    expect(items[0]).toMatchObject({
      label: "Customer ID",
      insertText: "customer_id",
      filterText: "cu",
      detail: "string · uuid · internal",
      documentation: "The number that identifies one customer across systems.",
      replace: { offset: start, length: 2 },
    });
    items[0]?.onAccept?.();
    expect(onPick).toHaveBeenCalledWith("term-1");
  });

  it("marks a Proposed term and works inside a JSON name string", async () => {
    const { assist, fetchTerms } = setup(undefined, [
      termListItemFixture({
        id: "term-2",
        name: "Customer tier",
        state: "proposed",
        format: null,
      }),
    ]);
    const start = JSON_DOC.indexOf('"cust"') + 1;
    const items = await assist.suggest(JSON_DOC, start + 4);
    expect(fetchTerms).toHaveBeenCalledWith("cust");
    expect(items[0]).toMatchObject({
      insertText: "customer_tier",
      detail: "string · internal · proposed",
      replace: { offset: start, length: 4 },
    });
  });

  it("asks nothing outside a column name, for a short prefix or an unparsable buffer", async () => {
    const { assist, fetchTerms } = setup();
    const start = YAML.indexOf("name: cu\n") + "name: ".length;
    expect(await assist.suggest(YAML, start + 1)).toEqual([]);
    expect(await assist.suggest(YAML, YAML.indexOf("string"))).toEqual([]);
    // The schema object's own name is not a column.
    expect(await assist.suggest(YAML, YAML.indexOf("orders") + 3)).toEqual([]);
    expect(await assist.suggest("schema: [", 9)).toEqual([]);
    expect(fetchTerms).not.toHaveBeenCalled();
  });
});

describe("hover", () => {
  const at = (needle: string) => YAML.indexOf(needle) + 2;

  it("shows the pinned term of a linked column: name, version, state and meaning", async () => {
    const { assist } = setup();
    expect(await assist.hover(YAML, at("customer_id"))).toBe(
      "Customer ID · version 1.2 · approved\n\nThe number that identifies one customer.",
    );
  });

  it("shows only what the answer holds for a hidden or out-of-chain term", async () => {
    const hidden = setup(
      answer([
        spec({
          status: "not_available",
          name: null,
          version: null,
          meaning: null,
        }),
      ]),
    );
    expect(await hidden.assist.hover(YAML, at("customer_id"))).toBe(
      "Linked to a glossary term that is not available to you.",
    );
    const outside = setup(
      answer([spec({ status: "outside_chain", meaning: null })]),
    );
    expect(await outside.assist.hover(YAML, at("customer_id"))).toBe(
      "Linked to Customer ID, a term outside this contract's folders.",
    );
  });

  it("previews the matched term of an unlinked look-alike, quoted names included", async () => {
    const { assist } = setup();
    expect(await assist.hover(YAML, at("cust_id"))).toBe(
      "Looks like Customer ID (proposed, equals its abbreviation). Not linked.\n\nThe number that identifies one customer.",
    );
  });

  it("answers null elsewhere, before any answer, and without a request", async () => {
    const { assist, fetchTerms } = setup();
    expect(await assist.hover(YAML, at("logicalType"))).toBeNull();
    expect(await assist.hover(YAML, at("name: cu\n") + 6)).toBeNull();
    const none = setup(answer([]));
    expect(await none.assist.hover(YAML, at("customer_id"))).toBeNull();
    const empty = createGlossaryAssist({
      getModel: (text) => parseDocumentModel(text, "yaml"),
      getMatches: () => undefined,
      fetchTerms,
      onPick: vi.fn(),
    });
    expect(await empty.hover(YAML, at("customer_id"))).toBeNull();
    expect(fetchTerms).not.toHaveBeenCalled();
  });
});

describe("columnNameAt", () => {
  it("finds the column whose name value holds the offset, its end included", () => {
    const model = parseDocumentModel(YAML, "yaml");
    if (!model) throw new Error("fixture does not parse");
    const start = YAML.indexOf("'cust_id'") + 1;
    expect(columnNameAt(model, start)?.range).toEqual({
      start,
      end: start + "cust_id".length,
    });
    expect(columnNameAt(model, start + 7)?.column.name).toBe("cust_id");
    expect(columnNameAt(model, 0)).toBeNull();
  });
});
