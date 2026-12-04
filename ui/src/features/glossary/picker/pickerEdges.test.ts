// The picker engines on awkward drafts: odd shapes in the author's YAML or JSON are read without
// guessing, and every write that cannot be made safely is refused as a value, never thrown.
import { parse } from "yaml";
import { describe, expect, it, vi } from "vitest";
import { termListItemFixture } from "@/test/glossary-fixtures";
import {
  appendCustomPropertyEdit,
  applyTextEdit,
  bindColumnEdit,
  insertColumnEdit,
  isEditRefusal,
} from "./columnEdit";
import { insertTargetAt, parseDocumentModel } from "./documentModel";
import {
  columnNameAt,
  createGlossaryAssist,
  nameValueRange,
} from "./glossaryAssist";
import {
  bindingFindings,
  type BindingSpec,
  type TermMatches,
} from "./glossaryHints";
import { ORIGIN, TERM_ID, term } from "./testTerms";

const URL = `${ORIGIN}/api/v1/glossary/terms/${TERM_ID}/versions/1`;
const HEAD = "apiVersion: v3.2.0\nschema:\n  - name: o\n";
const column = (...lines: string[]) =>
  `${HEAD}    properties:\n      - name: a\n${lines.map((line) => `        ${line}\n`).join("")}`;
const jsonDoc = (properties: unknown) =>
  JSON.stringify(
    { apiVersion: "v3.2.0", schema: [{ name: "o", properties }] },
    null,
    2,
  );
const ENTRY = { property: "optOut", value: "yes" };

function model(text: string, language: "yaml" | "json" = "yaml") {
  const parsed = parseDocumentModel(text, language);
  if (!parsed) throw new Error("fixture does not parse");
  return parsed;
}

describe("insertColumnEdit refuses what it cannot write safely", () => {
  const insert = (
    text: string,
    language: "yaml" | "json",
    at: string,
    source = term(),
  ) =>
    insertColumnEdit(text, language, text.indexOf(at), source, {
      origin: ORIGIN,
    });

  it("refuses a properties key that is not a list (YAML and JSON)", () => {
    expect(insert(`${HEAD}    properties: later\n`, "yaml", "name: o")).toEqual(
      { reason: "no-schema" },
    );
    expect(insert(jsonDoc("later"), "json", '"o"')).toEqual({
      reason: "no-schema",
    });
  });

  it("answers a refusal, not an exception, when the term cannot be rendered", () => {
    const broken = term({ name: null as unknown as string });
    expect(insert(column(), "yaml", "name: a", broken)).toEqual({
      reason: "not-parsed",
    });
    expect(
      bindColumnEdit(column(), "yaml", column().indexOf("name: a"), broken),
    ).toEqual({ reason: "not-parsed" });
  });
});

describe("bindColumnEdit on existing links", () => {
  const bind = (text: string, language: "yaml" | "json" = "yaml") =>
    bindColumnEdit(text, language, text.indexOf("name: a"), term(), {
      origin: ORIGIN,
    });

  it.each([
    ["a text value", "authoritativeDefinitions: none"],
    ["an empty list", "authoritativeDefinitions: []"],
  ])("refuses links that are %s", (_name, line) => {
    expect(bind(column(line))).toEqual({ reason: "unsafe-edit" });
  });

  it("refuses a JSON column whose links are not a list", () => {
    const text = jsonDoc([{ name: "a", authoritativeDefinitions: "none" }]);
    const result = bindColumnEdit(text, "json", text.indexOf('"a"'), term());
    expect(isEditRefusal(result)).toBe(true);
  });

  it("appends only the link when the column already holds every term key", () => {
    const text = column(
      "authoritativeDefinitions:",
      "  - type: businessDefinition",
      "    url: https://wiki.example/a",
    );
    const bare = term({
      logical_type: "",
      meaning: "",
      format: null,
      classification: "",
      examples: [],
      allowed_values: [],
      synonyms: [],
      unit: null,
    });
    const edit = bindColumnEdit(text, "yaml", text.indexOf("name: a"), bare, {
      origin: ORIGIN,
    });
    if (isEditRefusal(edit)) throw new Error(edit.reason);
    const next = parse(applyTextEdit(text, edit)) as {
      schema: { properties: Record<string, unknown>[] }[];
    };
    const written = next.schema[0]?.properties[0];
    expect(Object.keys(written ?? {})).toEqual([
      "name",
      "authoritativeDefinitions",
    ]);
    expect(written?.authoritativeDefinitions).toHaveLength(2);
  });
});

describe("appendCustomPropertyEdit refusals", () => {
  const POINTER = "/schema/0/properties/0";
  const append = (text: string, pointer = POINTER) =>
    appendCustomPropertyEdit(text, "yaml", pointer, ENTRY);

  it("names why nothing can be appended", () => {
    expect(append("schema: [")).toEqual({ reason: "not-parsed" });
    expect(append(column(), "/schema/9/properties/0")).toEqual({
      reason: "no-column",
    });
    expect(append(`${HEAD}    properties:\n      - {name: a}\n`)).toEqual({
      reason: "flow-style",
    });
    expect(append(column("customProperties: none"))).toEqual({
      reason: "unsafe-edit",
    });
    expect(append(column("customProperties: []"))).toEqual({
      reason: "unsafe-edit",
    });
    expect(append(column("customProperties: [{property: x}]"))).toEqual({
      reason: "flow-style",
    });
  });

  it("answers a refusal for a JSON list that is not a list", () => {
    const text = jsonDoc([{ name: "a", customProperties: "none" }]);
    const result = appendCustomPropertyEdit(text, "json", POINTER, ENTRY);
    expect(isEditRefusal(result)).toBe(true);
  });
});

describe("parseDocumentModel on odd shapes", () => {
  it("reads only the values that have the expected shape", () => {
    const text = jsonDoc([
      "not a column",
      {
        name: "a",
        enum: ["bare", { value: 1 }, { value: true }, { value: {} }],
        customProperties: "none",
        authoritativeDefinitions: [{ type: "glossary" }, { url: 4 }],
      },
      {
        name: "b",
        quality: [
          "x",
          { metric: "rowCount" },
          { metric: "invalidValues" },
          { metric: "invalidValues", arguments: { validValues: [1, null] } },
        ],
        customProperties: [{ property: "other" }],
      },
      { name: "c", quality: [{ metric: "invalidValues", arguments: {} }] },
    ]);
    const [a, b, c] = model(text, "json").columns;
    expect(a).toMatchObject({
      pointer: "/schema/0/properties/1",
      allowedValues: ["1", "true"],
      unit: null,
      bindings: [],
    });
    expect(b).toMatchObject({ allowedValues: ["1"], unit: null });
    expect(c?.allowedValues).toBeNull();
  });

  it("skips schema entries that are not mappings and a schema that is not a list", () => {
    expect(
      model(
        "apiVersion: v3.2.0\nschema:\n  - text\n  - name: t\n",
      ).schemaObjects.map((object) => object.pointer),
    ).toEqual(["/schema/1"]);
    expect(model("schema: none\n").columns).toEqual([]);
    expect(model('{"schema": {}}', "json").schemaObjects).toEqual([]);
    expect(parseDocumentModel("[1]", "json")).toBeNull();
    expect(parseDocumentModel("- a\n", "yaml")).toBeNull();
  });

  it("gives null instead of throwing when the parser fails on the buffer", () => {
    // An alias without its anchor parses, then fails while the data is built.
    expect(parseDocumentModel("a: *missing\n", "yaml")).toBeNull();
  });

  it("puts a column into the only schema object when the cursor is outside it", () => {
    const only = model(column());
    expect(insertTargetAt(only, 0)).toMatchObject({
      index: 1,
      holder: { pointer: "/schema/0" },
    });
  });
});

describe("assist on odd column names", () => {
  const text = column("logicalType: string");

  it("has no name range for a missing or non-text name", () => {
    const yaml = model(
      `${HEAD}    properties:\n      - name: [x]\n      - id: 1\n`,
    );
    expect(yaml.columns.map(nameValueRange)).toEqual([null, null]);
    const json = model(jsonDoc([{ name: 4 }, { id: 1 }]), "json");
    expect(json.columns.map(nameValueRange)).toEqual([null, null]);
    expect(columnNameAt(json, json.columns[0]?.range.start ?? 0)).toBeNull();
  });

  const matches = (spec: Partial<BindingSpec>): TermMatches => ({
    columns: [],
    bindings: [
      {
        term_id: TERM_ID,
        major: 1,
        status: "resolved",
        name: null,
        state: null,
        version: null,
        meaning: null,
        logical_type: null,
        format: null,
        classification: null,
        allowed_values: null,
        unit: null,
        ...spec,
      },
    ],
  });
  const bound = column(
    "authoritativeDefinitions:",
    `  - { type: glossary, url: "${URL}" }`,
  );
  const assistFor = (answer: TermMatches, source = bound) =>
    createGlossaryAssist({
      getModel: () => parseDocumentModel(source, "yaml"),
      getMatches: () => answer,
      fetchTerms: vi.fn(() => Promise.resolve([termListItemFixture()])),
      onPick: vi.fn(),
    });
  const at = bound.indexOf("name: a") + "name: a".length;

  it("hovers with the pinned major and a placeholder name when the answer lacks them", async () => {
    const shown = await assistFor(matches({})).hover(bound, at);
    expect(shown).toContain("version 1");
    const outside = await assistFor(matches({ status: "outside_chain" })).hover(
      bound,
      at,
    );
    expect(outside).toMatch(/outside this contract's folders/);
  });

  it("hovers nothing for a link the answer does not cover, an unnamed column or no model", async () => {
    expect(await assistFor(matches({ major: 9 })).hover(bound, at)).toBeNull();
    expect(
      await assistFor(matches({}), text).hover(
        text,
        text.indexOf("name: a") + 6,
      ),
    ).toBeNull();
    const none = createGlossaryAssist({
      getModel: () => null,
      getMatches: () => undefined,
      fetchTerms: vi.fn(),
      onPick: vi.fn(),
    });
    expect(await none.hover(text, 0)).toBeNull();
    expect(await none.suggest(text, 0)).toEqual([]);
  });

  it("builds a suggestion detail from the parts the term has", async () => {
    const draft = column().replace("name: a", "name: cu");
    const assist = createGlossaryAssist({
      getModel: () => parseDocumentModel(draft, "yaml"),
      getMatches: () => undefined,
      fetchTerms: () =>
        Promise.resolve([
          termListItemFixture({ format: "", classification: null as never }),
        ]),
      onPick: vi.fn(),
    });
    const [item] = await assist.suggest(draft, draft.indexOf("cu") + 2);
    expect(item?.detail).toBe("string");
  });
});

describe("bindingFindings with gaps in the answer", () => {
  const specFor = (overrides: Partial<BindingSpec>): BindingSpec => ({
    term_id: TERM_ID,
    major: 1,
    status: "resolved",
    name: null,
    state: "approved",
    version: null,
    meaning: null,
    logical_type: null,
    format: null,
    classification: null,
    allowed_values: null,
    unit: null,
    ...overrides,
  });
  const draft = (apiVersion: string, extra: Record<string, unknown>) =>
    model(
      JSON.stringify({
        apiVersion,
        schema: [
          {
            name: "t",
            properties: [
              {
                authoritativeDefinitions: [{ type: "glossary", url: URL }],
                ...extra,
              },
            ],
          },
        ],
      }),
      "json",
    );

  it("names an unnamed column and term, and says none for an emptied value list", () => {
    const rows = bindingFindings(draft("v3.2.0", { enum: [] }), [
      specFor({ allowed_values: ["A"] }),
    ]);
    expect(rows).toHaveLength(1);
    expect(rows[0]?.message).toContain("none");
    expect(rows[0]?.message).toContain("(version 1)");
    expect(rows[0]?.pointer).toBe("/schema/0/properties/0/enum");
  });

  it("points a 3.2 column without enum or invalidValues check at its name", () => {
    const rows = bindingFindings(
      draft("v3.2.0", {
        quality: [
          { metric: "invalidValues", arguments: { validValues: ["B"] } },
        ],
      }),
      [specFor({ allowed_values: ["A"] })],
    );
    expect(rows[0]?.pointer).toBe("/schema/0/properties/0/quality/0");
    const same = bindingFindings(draft("v3.1.0", { enum: [{ value: "B" }] }), [
      specFor({ allowed_values: ["A"] }),
    ]);
    expect(same[0]?.pointer).toBe("/schema/0/properties/0/name");
  });

  it("warns for an outside-chain term that sent no name", () => {
    const rows = bindingFindings(draft("v3.2.0", {}), [
      specFor({ status: "outside_chain" }),
    ]);
    expect(rows).toHaveLength(1);
    expect(rows[0]?.message).toContain("outside this contract's folder");
  });
});
