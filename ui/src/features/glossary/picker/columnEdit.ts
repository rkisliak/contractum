// The glossary picker's writes into the author's draft: insert a term's column, or bind the column
// under the cursor to a term. The server never rewrites a document (contracts keep the author's
// bytes), so every write is one text edit made here and applied by the editor as one undo step.
//
// Each edit inserts text at one place and never re-serialises the buffer. Values are rendered by
// the `yaml` library or by `JSON.stringify` and `jsonc-parser`, so term text is always quoted when
// it must be. Before an edit is returned, the result is parsed again and must equal the old
// document plus exactly the new data; anything else is refused. A refusal is a value with a
// reason, never an exception and never a guess.
import {
  applyEdits,
  format,
  modify,
  type Edit,
  type FormattingOptions,
} from "jsonc-parser";
import { Document, isSeq, type YAMLMap } from "yaml";
import type { DocumentLanguage } from "@/features/editor/pointerMap";
import {
  termToOdcsProperty,
  type OdcsProperty,
  type OdcsTermSource,
} from "../odcs";
import {
  columnAt,
  insertTargetAt,
  lineEndAfter,
  lineStart,
  parseDocumentModel,
  type DocumentModel,
  type JsonPath,
  type SchemaColumn,
  type SchemaObject,
} from "./documentModel";

export type TextEdit = { offset: number; length: number; text: string };

export type EditRefusalReason =
  | "not-parsed"
  | "unsupported-api-version"
  | "no-schema"
  | "flow-style"
  | "already-bound"
  | "no-column"
  | "unsafe-edit";

export type EditRefusal = { reason: EditRefusalReason };

export type EditOptions = { origin?: string };

export function isEditRefusal(
  value: TextEdit | EditRefusal,
): value is EditRefusal {
  return "reason" in value;
}

/** `text` with `edit` applied. */
export function applyTextEdit(text: string, edit: TextEdit): string {
  return (
    text.slice(0, edit.offset) +
    edit.text +
    text.slice(edit.offset + edit.length)
  );
}

/** The one edit that turns `before` into `after`: their common prefix and suffix stay. */
export function foldEdit(before: string, after: string): TextEdit {
  const limit = Math.min(before.length, after.length);
  let prefix = 0;
  while (prefix < limit && before[prefix] === after[prefix]) prefix += 1;
  let suffix = 0;
  while (
    suffix < limit - prefix &&
    before[before.length - 1 - suffix] === after[after.length - 1 - suffix]
  )
    suffix += 1;
  return {
    offset: prefix,
    length: before.length - prefix - suffix,
    text: after.slice(prefix, after.length - suffix),
  };
}

const refuse = (reason: EditRefusalReason): EditRefusal => ({ reason });

function eolOf(text: string): string {
  return text.includes("\r\n") ? "\r\n" : "\n";
}

// ---------------------------------------------------------------------------------------------
// The result check: parse the edited text and compare it with the expected data.

type Plain = Record<string, unknown>;

function isPlain(value: unknown): value is Plain {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function deepEqual(left: unknown, right: unknown): boolean {
  if (Array.isArray(left) || Array.isArray(right)) {
    if (!Array.isArray(left) || !Array.isArray(right)) return false;
    return (
      left.length === right.length &&
      left.every((value, index) => deepEqual(value, right[index]))
    );
  }
  if (isPlain(left) || isPlain(right)) {
    if (!isPlain(left) || !isPlain(right)) return false;
    const keys = Object.keys(left);
    return (
      keys.length === Object.keys(right).length &&
      keys.every((key) => key in right && deepEqual(left[key], right[key]))
    );
  }
  return Object.is(left, right);
}

function holderData(data: unknown, path: JsonPath): Plain | null {
  let node = data;
  for (const segment of path) {
    if (typeof segment === "number")
      node = Array.isArray(node) ? (node[segment] as unknown) : undefined;
    else node = isPlain(node) ? node[segment] : undefined;
  }
  return isPlain(node) ? node : null;
}

/** The edit, when the edited text parses to `expect(old data)`; else an `unsafe-edit` refusal. */
function checked(
  model: DocumentModel,
  edit: TextEdit,
  expect: (data: unknown) => boolean,
): TextEdit | EditRefusal {
  const expected: unknown = structuredClone(model.data);
  if (!expect(expected)) return refuse("unsafe-edit");
  const next = parseDocumentModel(
    applyTextEdit(model.text, edit),
    model.language,
  );
  return next && deepEqual(next.data, expected) ? edit : refuse("unsafe-edit");
}

// ---------------------------------------------------------------------------------------------
// YAML: render with the yaml library, re-indent, insert at the start of a line.

/** `value` as block YAML lines (no comment), each indented by `indent` spaces. */
function yamlLines(value: unknown, indent: number): string[] {
  const rendered = new Document(value).toString({ lineWidth: 0 });
  const pad = " ".repeat(indent);
  return rendered
    .replace(/\n$/, "")
    .split("\n")
    .map((line) => (line === "" ? line : pad + line));
}

function columnOf(text: string, offset: number): number {
  return offset - lineStart(text, offset);
}

/** Inserts `lines` at the start of the line after `after` (adds a line break at a final line). */
function yamlInsertion(text: string, after: number, lines: string[]): TextEdit {
  const eol = eolOf(text);
  const offset = lineEndAfter(text, after);
  const body = lines.join(eol);
  const finalLine = offset === text.length && !text.endsWith("\n");
  return {
    offset,
    length: 0,
    text: finalLine ? eol + body : body + eol,
  };
}

function nodeEnd(node: { range?: [number, number, number] | null }): number {
  return node.range?.[2] ?? 0;
}

function yamlInsertColumn(
  text: string,
  holder: SchemaObject | SchemaColumn,
  index: number,
  property: OdcsProperty,
): TextEdit | EditRefusal {
  if (holder.source.language !== "yaml") return refuse("not-parsed");
  const map: YAMLMap = holder.source.node;
  if (map.flow === true) return refuse("flow-style");
  const list: unknown = map.get("properties", true);
  if (list === undefined) {
    // No `properties` key yet: add it after the holder's last key, at the holder's key indent.
    const keyIndent = columnOf(text, map.range?.[0] ?? 0);
    const lines = [
      " ".repeat(keyIndent) + "properties:",
      ...yamlLines([property], keyIndent + 2),
    ];
    return yamlInsertion(text, nodeEnd(map), lines);
  }
  if (!isSeq(list)) return refuse("no-schema");
  if (list.flow === true) return refuse("flow-style");
  const previous = list.items[Math.min(index, list.items.length) - 1] as
    { range?: [number, number, number] | null } | undefined;
  if (!previous?.range) return refuse("no-schema");
  const dashIndent = columnOf(text, list.range?.[0] ?? 0);
  return yamlInsertion(
    text,
    nodeEnd(previous),
    yamlLines([property], dashIndent),
  );
}

// ---------------------------------------------------------------------------------------------
// JSON: jsonc-parser locates and writes the value, then only the inserted range is formatted.

function jsonFormatting(text: string): FormattingOptions {
  const eol = eolOf(text);
  const indent = /\n([ \t]+)\S/.exec(text)?.[1] ?? "  ";
  return indent.startsWith("\t")
    ? { insertSpaces: false, tabSize: 4, eol }
    : { insertSpaces: true, tabSize: indent.length, eol };
}

/** Applies raw insert edits one by one and formats only the text each one inserted. */
function jsonApply(
  text: string,
  steps: ((current: string) => Edit[])[],
): string {
  const options = jsonFormatting(text);
  let current = text;
  for (const step of steps) {
    for (const edit of step(current)) {
      const inserted = applyEdits(current, [edit]);
      const formatted = format(
        inserted,
        { offset: edit.offset, length: edit.content.length },
        { ...options, keepLines: false },
      );
      current = applyEdits(inserted, formatted);
    }
  }
  return current;
}

function jsonInsertColumn(
  text: string,
  holder: SchemaObject | SchemaColumn,
  index: number,
  property: OdcsProperty,
): TextEdit | EditRefusal {
  const source = holder.source;
  if (source.language !== "json") return refuse("not-parsed");
  if (holder.properties === "other") return refuse("no-schema");
  const path = holder.path;
  const object = source.node;
  const after = jsonApply(text, [
    (current) => {
      if (holder.properties === "missing")
        return modify(current, [...path, "properties"], [property], {});
      if (index >= holder.propertyCount)
        return modify(current, [...path, "properties", index], property, {
          isArrayInsertion: true,
        });
      // In the middle of the list: right after the column before the insertion point.
      const list = object.children?.find(
        (child) => child.children?.[0]?.value === "properties",
      )?.children?.[1];
      const previous = list?.children?.[index - 1];
      if (!previous) return [];
      return [
        {
          offset: previous.offset + previous.length,
          length: 0,
          content: "," + JSON.stringify(property),
        },
      ];
    },
  ]);
  return after === text ? refuse("no-schema") : foldEdit(text, after);
}

// ---------------------------------------------------------------------------------------------
// The public edits.

function modelFor(
  text: string,
  language: DocumentLanguage,
): DocumentModel | EditRefusal {
  const model = parseDocumentModel(text, language);
  if (!model) return refuse("not-parsed");
  if (!model.apiVersion) return refuse("unsupported-api-version");
  return model;
}

/**
 * The edit that inserts `term`'s column (`termToOdcsProperty` for the buffer's own apiVersion) at
 * the cursor: right after the column under the cursor, else at the end of the schema object
 * holding the cursor, else at the end of the only schema object.
 */
export function insertColumnEdit(
  text: string,
  language: DocumentLanguage,
  offset: number,
  term: OdcsTermSource,
  options: EditOptions = {},
): TextEdit | EditRefusal {
  try {
    const model = modelFor(text, language);
    if ("reason" in model) return model;
    const apiVersion = model.apiVersion;
    if (!apiVersion) return refuse("unsupported-api-version");
    const target = insertTargetAt(model, offset);
    if (!target) return refuse("no-schema");
    const { holder, index } = target;
    if (holder.properties === "flow" || holder.flow)
      return refuse("flow-style");
    const property = termToOdcsProperty(term, apiVersion, options);
    const edit =
      language === "json"
        ? jsonInsertColumn(text, holder, index, property)
        : yamlInsertColumn(text, holder, index, property);
    if (isEditRefusal(edit)) return edit;
    return checked(model, edit, (data) => {
      const node = holderData(data, holder.path);
      if (!node) return false;
      const list = node.properties ?? [];
      if (!Array.isArray(list)) return false;
      list.splice(index, 0, structuredClone(property));
      node.properties = list;
      return true;
    });
  } catch {
    return refuse("not-parsed");
  }
}

// ---------------------------------------------------------------------------------------------
// Bind: add the term keys a column lacks and one glossary entry, never touching the author's keys.

/** The term keys `column` lacks (its `name` and links aside), in the term's key order. */
function missingKeys(column: SchemaColumn, property: OdcsProperty): Plain {
  const missing: Plain = {};
  for (const [key, value] of Object.entries(property))
    if (
      key !== "name" &&
      key !== "authoritativeDefinitions" &&
      !column.keys.includes(key)
    )
      missing[key] = value;
  return missing;
}

function yamlBind(
  text: string,
  column: SchemaColumn,
  missing: Plain,
  entry: unknown,
): TextEdit | EditRefusal {
  if (column.source.language !== "yaml") return refuse("not-parsed");
  const map: YAMLMap = column.source.node;
  const keyIndent = columnOf(text, map.range?.[0] ?? 0);
  const keyLines =
    Object.keys(missing).length > 0 ? yamlLines(missing, keyIndent) : [];
  const links: unknown = map.get("authoritativeDefinitions", true);
  if (links === undefined)
    return yamlInsertion(
      text,
      nodeEnd(map),
      yamlLines({ ...missing, authoritativeDefinitions: [entry] }, keyIndent),
    );
  if (!isSeq(links) || links.items.length === 0) return refuse("unsafe-edit");
  if (links.flow === true) return refuse("flow-style");
  // One insertion point: the new link ends the list, and the missing keys follow it at the
  // column's key indent (still keys of the column).
  const dashIndent = columnOf(text, links.range?.[0] ?? 0);
  return yamlInsertion(text, nodeEnd(links), [
    ...yamlLines([entry], dashIndent),
    ...keyLines,
  ]);
}

function jsonBind(
  text: string,
  column: SchemaColumn,
  missing: Plain,
  entry: unknown,
): TextEdit | EditRefusal {
  const path = column.path;
  const keys = column.keys;
  const steps: ((current: string) => Edit[])[] = [];
  if (keys.includes("authoritativeDefinitions"))
    steps.push((current) =>
      modify(current, [...path, "authoritativeDefinitions", -1], entry, {
        isArrayInsertion: true,
      }),
    );
  for (const [key, value] of Object.entries(missing))
    steps.push((current) => modify(current, [...path, key], value, {}));
  if (!keys.includes("authoritativeDefinitions"))
    steps.push((current) =>
      modify(current, [...path, "authoritativeDefinitions"], [entry], {}),
    );
  return foldEdit(text, jsonApply(text, steps));
}

/**
 * The edit that binds the column under the cursor to `term`: it adds the term keys the column
 * lacks and appends one glossary entry to its `authoritativeDefinitions`. Keys the author wrote
 * (and `name`) stay as written, so a difference shows as drift instead of being overwritten.
 */
export function bindColumnEdit(
  text: string,
  language: DocumentLanguage,
  offset: number,
  term: OdcsTermSource,
  options: EditOptions = {},
): TextEdit | EditRefusal {
  try {
    const model = modelFor(text, language);
    if ("reason" in model) return model;
    const apiVersion = model.apiVersion;
    if (!apiVersion) return refuse("unsupported-api-version");
    const column = columnAt(model, offset);
    if (!column) return refuse("no-column");
    if (column.bindings.length > 0) return refuse("already-bound");
    if (column.flow) return refuse("flow-style");
    const property = termToOdcsProperty(term, apiVersion, options);
    const entry = property.authoritativeDefinitions?.[0];
    if (!entry) return refuse("unsafe-edit");
    const missing = missingKeys(column, property);
    const edit =
      language === "json"
        ? jsonBind(text, column, missing, entry)
        : yamlBind(text, column, missing, entry);
    if (isEditRefusal(edit)) return edit;
    return checked(model, edit, (data) => {
      const node = holderData(data, column.path);
      if (!node) return false;
      Object.assign(node, structuredClone(missing));
      const links = node.authoritativeDefinitions ?? [];
      if (!Array.isArray(links)) return false;
      links.push(structuredClone(entry));
      node.authoritativeDefinitions = links;
      return true;
    });
  } catch {
    return refuse("not-parsed");
  }
}

// ---------------------------------------------------------------------------------------------
// Custom properties: append one entry to a column's `customProperties` list (the opt-out marker).

function yamlAppendCustom(
  text: string,
  column: SchemaColumn,
  entry: Plain,
): TextEdit | EditRefusal {
  if (column.source.language !== "yaml") return refuse("not-parsed");
  const map: YAMLMap = column.source.node;
  const keyIndent = columnOf(text, map.range?.[0] ?? 0);
  const list: unknown = map.get("customProperties", true);
  if (list === undefined)
    return yamlInsertion(
      text,
      nodeEnd(map),
      yamlLines({ customProperties: [entry] }, keyIndent),
    );
  if (!isSeq(list) || list.items.length === 0) return refuse("unsafe-edit");
  if (list.flow === true) return refuse("flow-style");
  const dashIndent = columnOf(text, list.range?.[0] ?? 0);
  return yamlInsertion(text, nodeEnd(list), yamlLines([entry], dashIndent));
}

function jsonAppendCustom(
  text: string,
  column: SchemaColumn,
  entry: Plain,
): TextEdit {
  const path = column.path;
  const has = column.keys.includes("customProperties");
  return foldEdit(
    text,
    jsonApply(text, [
      (current) =>
        has
          ? modify(current, [...path, "customProperties", -1], entry, {
              isArrayInsertion: true,
            })
          : modify(current, [...path, "customProperties"], [entry], {}),
    ]),
  );
}

/**
 * The edit that appends `entry` to the `customProperties` list of the column at `pointer` (RFC
 * 6901, for example `/schema/0/properties/2`), creating the list when the column has none. Like
 * every edit here it inserts text at one place and is refused unless the result parses to the old
 * document plus exactly that entry.
 */
export function appendCustomPropertyEdit(
  text: string,
  language: DocumentLanguage,
  pointer: string,
  entry: Record<string, string>,
): TextEdit | EditRefusal {
  try {
    const model = modelFor(text, language);
    if ("reason" in model) return model;
    const column = model.columns.find((found) => found.pointer === pointer);
    if (!column) return refuse("no-column");
    if (column.flow) return refuse("flow-style");
    const edit =
      language === "json"
        ? jsonAppendCustom(text, column, entry)
        : yamlAppendCustom(text, column, entry);
    if (isEditRefusal(edit)) return edit;
    return checked(model, edit, (data) => {
      const node = holderData(data, column.path);
      if (!node) return false;
      const list = node.customProperties ?? [];
      if (!Array.isArray(list)) return false;
      list.push(structuredClone(entry));
      node.customProperties = list;
      return true;
    });
  } catch {
    return refuse("not-parsed");
  }
}
