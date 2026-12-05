// A source-range model of the ODCS schema in the editor buffer, for the glossary picker. It walks
// the same shapes as `dc_odcs.terms.iter_properties`: every `schema[i].properties[j]`, their nested
// `properties` and an array property's `items` (a property of its own, which may hold
// `properties`). Each schema object and column keeps its JSON path, its source range and the source
// node, so the edits in columnEdit.ts can write at one offset without re-serialising the buffer.
//
// The buffer is arbitrary author text: every parser call is wrapped, and a buffer that does not
// parse gives null (the picker then offers no edit). The model is built on demand, never per key.
import {
  findNodeAtLocation,
  getNodeValue,
  parseTree,
  type Node as JsonNode,
  type ParseError,
} from "jsonc-parser";
import { isMap, isSeq, parseDocument, type Document, type YAMLMap } from "yaml";
import type { DocumentLanguage } from "@/features/editor/pointerMap";
import { ODCS_API_VERSIONS, type OdcsApiVersion } from "../odcs";
import { parseTermBindingUrl, type TermBindingRef } from "./termBindings";

export type SourceRange = { start: number; end: number };
export type JsonPath = (string | number)[];

/** The parsed node behind a schema object or column; only the edit module reads it. */
export type SourceNode =
  | { language: "yaml"; node: YAMLMap; doc: Document }
  | { language: "json"; node: JsonNode };

/** The state of a node's `properties` key: a block list, a flow list, absent, or something else. */
export type PropertiesState = "block" | "flow" | "missing" | "other";

type PropertyHolder = {
  /** RFC 6901 pointer, for example `/schema/0/properties/2`. */
  pointer: string;
  path: JsonPath;
  /** From the start of the node's first line to the end of its last line. */
  range: SourceRange;
  source: SourceNode;
  /** The node is a YAML flow mapping (`{ name: a }`). JSON is never flow. */
  flow: boolean;
  properties: PropertiesState;
  propertyCount: number;
};

export type SchemaObject = PropertyHolder & {
  kind: "schema";
  name: string | null;
};

export type SchemaColumn = PropertyHolder & {
  kind: "column";
  name: string | null;
  /** The keys the author wrote, in document order. */
  keys: string[];
  /** The pointer of the schema object or column whose `properties` list holds this column; null for `items`. */
  parent: string | null;
  /** The column's position in its parent's `properties` list; -1 for `items`. */
  index: number;
  logicalType: string | null;
  format: string | null;
  classification: string | null;
  /** 3.2 `enum[].value`, else 3.1 `quality[metric=invalidValues].arguments.validValues`. */
  allowedValues: string[] | null;
  /** The `customProperties` entry whose `property` is `unit`. */
  unit: string | null;
  bindings: TermBindingRef[];
};

export type DocumentModel = {
  language: DocumentLanguage;
  text: string;
  apiVersion: OdcsApiVersion | null;
  schemaObjects: SchemaObject[];
  /** Every column in document order (depth first, `items` included). */
  columns: SchemaColumn[];
  /** The whole document as plain data (duplicate keys: the last one wins, as in dc_odcs). */
  data: unknown;
};

/** Where a new column goes: the holder whose `properties` list gets it, at `index`. */
export type InsertTarget = {
  holder: SchemaObject | SchemaColumn;
  index: number;
};

type Plain = Record<string, unknown>;

function isPlain(value: unknown): value is Plain {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function stringAt(value: unknown, key: string): string | null {
  if (!isPlain(value)) return null;
  const found = value[key];
  return typeof found === "string" ? found : null;
}

function scalarText(value: unknown): string | null {
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean")
    return String(value);
  return null;
}

function allowedValuesOf(column: Plain): string[] | null {
  const values = column.enum;
  if (Array.isArray(values))
    return values
      .map((entry) => (isPlain(entry) ? scalarText(entry.value) : null))
      .filter((entry): entry is string => entry !== null);
  const quality = column.quality;
  if (!Array.isArray(quality)) return null;
  for (const check of quality) {
    if (!isPlain(check) || check.metric !== "invalidValues") continue;
    const valid = isPlain(check.arguments)
      ? check.arguments.validValues
      : undefined;
    if (Array.isArray(valid))
      return valid
        .map(scalarText)
        .filter((entry): entry is string => entry !== null);
  }
  return null;
}

function unitOf(column: Plain): string | null {
  const custom = column.customProperties;
  if (!Array.isArray(custom)) return null;
  for (const entry of custom)
    if (isPlain(entry) && entry.property === "unit")
      return scalarText(entry.value);
  return null;
}

function bindingsOf(column: Plain): TermBindingRef[] {
  const definitions = column.authoritativeDefinitions;
  if (!Array.isArray(definitions)) return [];
  const out: TermBindingRef[] = [];
  for (const entry of definitions) {
    const url = stringAt(entry, "url");
    const binding = url === null ? null : parseTermBindingUrl(url);
    if (binding) out.push(binding);
  }
  return out;
}

function dataAt(data: unknown, path: JsonPath): unknown {
  let node = data;
  for (const segment of path) {
    if (typeof segment === "number") {
      if (!Array.isArray(node)) return undefined;
      node = node[segment] as unknown;
    } else {
      if (!isPlain(node)) return undefined;
      node = node[segment];
    }
  }
  return node;
}

function pointerOf(path: JsonPath): string {
  return path
    .map(
      (segment) =>
        `/${String(segment).replaceAll("~", "~0").replaceAll("/", "~1")}`,
    )
    .join("");
}

/** The offset of the first character of the line holding `offset`. */
export function lineStart(text: string, offset: number): number {
  return text.lastIndexOf("\n", offset - 1) + 1;
}

/** The offset just after the line holding `offset` (the next line's start, or the text's end). */
export function lineEndAfter(text: string, offset: number): number {
  if (offset > 0 && text[offset - 1] === "\n") return offset;
  const newline = text.indexOf("\n", offset);
  return newline === -1 ? text.length : newline + 1;
}

// One walk for both languages: an adapter gives the children and the ranges of one kind of node.
type Adapter<N> = {
  get: (node: N, key: string) => N | undefined;
  isMap: (node: N | undefined) => node is N;
  seqItems: (node: N | undefined) => (N | undefined)[] | null;
  isFlow: (node: N) => boolean;
  range: (node: N) => SourceRange;
  source: (node: N) => SourceNode;
};

function yamlAdapter(text: string, doc: Document): Adapter<unknown> {
  return {
    get: (node, key) => (node as YAMLMap).get(key, true),
    isMap: (node): node is unknown => isMap(node),
    seqItems: (node) => (isSeq(node) ? node.items : null),
    isFlow: (node) => (node as YAMLMap).flow === true,
    range: (node) => {
      const [start, , end] = (node as YAMLMap).range ?? [0, 0, 0];
      return { start: lineStart(text, start), end: lineEndAfter(text, end) };
    },
    source: (node) => ({ language: "yaml", node: node as YAMLMap, doc }),
  };
}

function jsonAdapter(): Adapter<JsonNode> {
  return {
    get: (node, key) => findNodeAtLocation(node, [key]),
    isMap: (node): node is JsonNode => node?.type === "object",
    seqItems: (node) => (node?.type === "array" ? (node.children ?? []) : null),
    isFlow: () => false,
    range: (node) => ({ start: node.offset, end: node.offset + node.length }),
    source: (node) => ({ language: "json", node }),
  };
}

function propertiesState<N>(
  adapter: Adapter<N>,
  node: N,
): { state: PropertiesState; count: number } {
  const value = adapter.get(node, "properties");
  if (value === undefined) return { state: "missing", count: 0 };
  const items = adapter.seqItems(value);
  if (items === null) return { state: "other", count: 0 };
  // A YAML flow list (`properties: []`) is refused by the edits; JSON lists are never flow.
  const flow = isSeq(value) && value.flow === true;
  return { state: flow ? "flow" : "block", count: items.length };
}

function walk<N>(
  adapter: Adapter<N>,
  root: N,
  data: unknown,
): { schemaObjects: SchemaObject[]; columns: SchemaColumn[] } {
  const schemaObjects: SchemaObject[] = [];
  const columns: SchemaColumn[] = [];
  const schema = adapter.seqItems(adapter.get(root, "schema"));
  if (schema === null) return { schemaObjects, columns };
  type Pending = {
    node: N;
    path: JsonPath;
    parent: string | null;
    index: number;
  };
  const holder = (node: N, path: JsonPath) => {
    const props = propertiesState(adapter, node);
    return {
      pointer: pointerOf(path),
      path,
      range: adapter.range(node),
      source: adapter.source(node),
      flow: adapter.isFlow(node),
      properties: props.state,
      propertyCount: props.count,
    };
  };
  const childrenOf = (node: N, path: JsonPath, pointer: string): Pending[] => {
    const out: Pending[] = [];
    const items = adapter.seqItems(adapter.get(node, "properties"));
    items?.forEach((child, index) => {
      if (adapter.isMap(child))
        out.push({
          node: child,
          path: [...path, "properties", index],
          parent: pointer,
          index,
        });
    });
    const element = adapter.get(node, "items");
    if (adapter.isMap(element))
      out.push({
        node: element,
        path: [...path, "items"],
        parent: null,
        index: -1,
      });
    return out;
  };
  // An explicit stack, never recursion, so a deeply nested buffer cannot exhaust the call stack.
  const stack: Pending[] = [];
  schema.forEach((element, index) => {
    if (!adapter.isMap(element)) return;
    const path: JsonPath = ["schema", index];
    const object: SchemaObject = {
      kind: "schema",
      name: stringAt(dataAt(data, path), "name"),
      ...holder(element, path),
    };
    schemaObjects.push(object);
    stack.push(...childrenOf(element, path, object.pointer).reverse());
    while (stack.length > 0) {
      const next = stack.pop();
      if (!next) break;
      const value = dataAt(data, next.path);
      const plain = isPlain(value) ? value : {};
      const column: SchemaColumn = {
        kind: "column",
        name: stringAt(plain, "name"),
        keys: Object.keys(plain),
        parent: next.parent,
        index: next.index,
        logicalType: stringAt(plain, "logicalType"),
        format: stringAt(plain.logicalTypeOptions, "format"),
        classification: stringAt(plain, "classification"),
        allowedValues: allowedValuesOf(plain),
        unit: unitOf(plain),
        bindings: bindingsOf(plain),
        ...holder(next.node, next.path),
      };
      columns.push(column);
      stack.push(...childrenOf(next.node, next.path, column.pointer).reverse());
    }
  });
  return { schemaObjects, columns };
}

function apiVersionOf(data: unknown): OdcsApiVersion | null {
  const value = stringAt(data, "apiVersion");
  return ODCS_API_VERSIONS.find((version) => version === value) ?? null;
}

function parseYaml(text: string): DocumentModel | null {
  const doc = parseDocument(text, {
    uniqueKeys: false,
    keepSourceTokens: true,
  });
  if (doc.errors.length > 0 || !isMap(doc.contents)) return null;
  const data: unknown = doc.toJS();
  const { schemaObjects, columns } = walk(
    yamlAdapter(text, doc),
    doc.contents,
    data,
  );
  return {
    language: "yaml",
    text,
    apiVersion: apiVersionOf(data),
    schemaObjects,
    columns,
    data,
  };
}

function parseJson(text: string): DocumentModel | null {
  const errors: ParseError[] = [];
  const root = parseTree(text, errors, { allowTrailingComma: false });
  if (!root || errors.length > 0 || root.type !== "object") return null;
  const data: unknown = getNodeValue(root);
  const { schemaObjects, columns } = walk(jsonAdapter(), root, data);
  return {
    language: "json",
    text,
    apiVersion: apiVersionOf(data),
    schemaObjects,
    columns,
    data,
  };
}

/** The schema model of `text`, or null when the buffer does not parse as a mapping. */
export function parseDocumentModel(
  text: string,
  language: DocumentLanguage,
): DocumentModel | null {
  try {
    return language === "json" ? parseJson(text) : parseYaml(text);
  } catch {
    return null;
  }
}

function contains(range: SourceRange, offset: number): boolean {
  return range.start <= offset && offset < range.end;
}

function smallest<T extends { range: SourceRange }>(
  nodes: readonly T[],
  offset: number,
): T | null {
  let best: T | null = null;
  for (const node of nodes)
    if (
      contains(node.range, offset) &&
      (best === null ||
        node.range.end - node.range.start < best.range.end - best.range.start)
    )
      best = node;
  return best;
}

/** The innermost column under the cursor, or null. */
export function columnAt(
  model: DocumentModel,
  offset: number,
): SchemaColumn | null {
  return smallest(model.columns, offset);
}

/**
 * Where a column inserted at the cursor goes: right after the column under the cursor; else at
 * the end of the `properties` of the schema object (or array `items`) holding the cursor; else at
 * the end of the only schema object; else nowhere (null).
 */
export function insertTargetAt(
  model: DocumentModel,
  offset: number,
): InsertTarget | null {
  const column = columnAt(model, offset);
  if (column) {
    if (column.parent === null)
      return { holder: column, index: column.propertyCount };
    const parent =
      model.schemaObjects.find((object) => object.pointer === column.parent) ??
      model.columns.find((other) => other.pointer === column.parent);
    if (parent) return { holder: parent, index: column.index + 1 };
  }
  const object =
    smallest(model.schemaObjects, offset) ??
    (model.schemaObjects.length === 1 ? model.schemaObjects[0] : undefined);
  return object ? { holder: object, index: object.propertyCount } : null;
}
