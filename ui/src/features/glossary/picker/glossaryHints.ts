// Glossary hints for the draft editor (Phase 21, D-04, D-05): pure functions from the buffer's
// document model and the `POST /glossary/term-matches` answer to findings-panel rows.
//
// - Look-alike: an unlinked column whose name equals a term's name, synonym or abbreviation key in
//   the contract's folder chain (PICK-04).
// - Drift: a linked column whose inline type, format, classification or allowed values differ from
//   the pinned term version (PICK-05). A field the column does not write is not drift.
// - Binding state: a link to a Proposed or deprecated term, a term you cannot see, or a term outside
//   the contract's folders (PICK-07).
//
// Every hint is a warning or an info row. Hints never feed Save, Validate or Publish: the server
// gate and the publish rules stay the authority (T-21-26).
import type { components } from "@/api/schema.gen";
import type { UnifiedFinding } from "@/features/contracts/report";
import { glossaryCopy } from "../copy";
import type { DocumentModel, SchemaColumn } from "./documentModel";
import { MAX_TERM_BINDINGS, type TermBindingRef } from "./termBindings";

type Schemas = components["schemas"];
export type TermMatchesBody = Schemas["GlossaryTermMatchesIn"];
export type TermMatches = Schemas["GlossaryTermMatchesOut"];
export type ColumnMatch = Schemas["GlossaryColumnMatchOut"];
export type MatchedTerm = Schemas["GlossaryMatchedTermOut"];
export type BindingSpec = Schemas["GlossaryBindingSpecOut"];

/** The route's caps: at most this many column names, each 1 to 512 characters. */
export const MAX_MATCH_COLUMNS = 1000;
export const MAX_MATCH_COLUMN_CHARS = 512;

const copy = glossaryCopy.picker.hints;

export type HintRequest = {
  body: TermMatchesBody;
  /** More distinct unlinked column names than the route takes: only the first ones were sent. */
  columnsCapped: boolean;
  /** More distinct bindings than the route takes: only the first ones were sent. */
  bindingsCapped: boolean;
};

// The route refuses a name with a control character (line breaks included) or over 512 characters;
// such a name can never match a term key, so it is left out instead of failing the whole request.
function sendableName(name: string | null): name is string {
  if (name === null || name.length === 0) return false;
  if (name.length > MAX_MATCH_COLUMN_CHARS) return false;
  for (let index = 0; index < name.length; index++) {
    const code = name.charCodeAt(index);
    if (code < 32 || code === 127) return false;
  }
  return true;
}

export function bindingKey(binding: { termId: string; major: number }): string {
  return `${binding.termId}/${String(binding.major)}`;
}

/**
 * The capped term-matches request for `model`: the distinct names of the unlinked columns and the
 * distinct bindings, in document order. Null when there is nothing to ask.
 */
export function hintRequest(
  model: DocumentModel,
  folderId: string,
): HintRequest | null {
  const names = new Set<string>();
  const bindings = new Map<string, TermBindingRef>();
  let columnsCapped = false;
  let bindingsCapped = false;
  for (const column of model.columns) {
    if (column.bindings.length === 0) {
      if (sendableName(column.name) && !names.has(column.name)) {
        if (names.size < MAX_MATCH_COLUMNS) names.add(column.name);
        else columnsCapped = true;
      }
      continue;
    }
    for (const binding of column.bindings) {
      const key = bindingKey(binding);
      if (bindings.has(key)) continue;
      if (bindings.size < MAX_TERM_BINDINGS) bindings.set(key, binding);
      else bindingsCapped = true;
    }
  }
  if (names.size === 0 && bindings.size === 0) return null;
  return {
    body: {
      folder_id: folderId,
      columns: [...names],
      bindings: [...bindings.values()].map((binding) => ({
        term_id: binding.termId,
        major: binding.major,
      })),
    },
    columnsCapped,
    bindingsCapped,
  };
}

function finding(
  id: string,
  group: "warning" | "info",
  message: string,
  pointer: string | null,
): UnifiedFinding {
  return {
    id: `glossary-${id}`,
    group,
    severity: group === "warning" ? "Warning" : "Info",
    source: copy.source,
    ruleKey: null,
    message,
    pointer,
    mode: null,
    paused: false,
  };
}

function namePointer(column: SchemaColumn): string {
  return `${column.pointer}/name`;
}

/** The terms each sent column name looks like, by the exact name sent. */
export function matchesByColumn(
  matches: TermMatches | undefined,
): Map<string, ColumnMatch> {
  return new Map(
    (matches?.columns ?? []).map((entry) => [entry.column, entry]),
  );
}

/** One warning per unlinked column whose name equals a visible term's key (PICK-04). */
export function lookAlikeFindings(
  model: DocumentModel,
  matches: TermMatches | undefined,
): UnifiedFinding[] {
  const byColumn = matchesByColumn(matches);
  const out: UnifiedFinding[] = [];
  for (const column of model.columns) {
    if (column.bindings.length > 0 || column.name === null) continue;
    const match = byColumn.get(column.name);
    const term = match?.terms[0];
    if (!match || !term) continue;
    const others = match.terms.length - 1;
    out.push(
      finding(
        `look-alike-${column.pointer}`,
        "warning",
        copy.lookAlike(
          column.name,
          term.name,
          term.matched_on,
          term.state === "proposed",
          others,
          match.more,
        ),
        namePointer(column),
      ),
    );
  }
  return out;
}

function sameText(a: string, b: string): boolean {
  return a.trim().toLowerCase() === b.trim().toLowerCase();
}

function sameSet(a: readonly string[], b: readonly string[]): boolean {
  const left = new Set(a);
  const right = new Set(b);
  if (left.size !== right.size) return false;
  for (const value of left) if (!right.has(value)) return false;
  return true;
}

function listText(values: readonly string[]): string {
  return values.length === 0 ? copy.none : values.join(", ");
}

function isPlain(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function dataAt(data: unknown, path: (string | number)[]): unknown {
  let node = data;
  for (const segment of path) {
    if (typeof segment === "number")
      node = Array.isArray(node) ? (node[segment] as unknown) : undefined;
    else node = isPlain(node) ? node[segment] : undefined;
  }
  return node;
}

/**
 * Where a column writes its allowed values, per ODCS version: the 3.2 `enum`, else (and always on
 * 3.1, which has no `enum`) the `quality` check with metric `invalidValues`.
 */
function allowedValuesPointer(
  model: DocumentModel,
  column: SchemaColumn,
): string {
  if (model.apiVersion !== "v3.1.0" && column.keys.includes("enum"))
    return `${column.pointer}/enum`;
  const quality = dataAt(model.data, [...column.path, "quality"]);
  if (Array.isArray(quality)) {
    const index = quality.findIndex(
      (check) => isPlain(check) && check.metric === "invalidValues",
    );
    if (index >= 0) return `${column.pointer}/quality/${String(index)}`;
  }
  return namePointer(column);
}

function driftFindings(
  model: DocumentModel,
  column: SchemaColumn,
  spec: BindingSpec,
): UnifiedFinding[] {
  const name = column.name ?? copy.unnamed;
  const term = spec.name ?? copy.unnamed;
  const version = spec.version ?? String(spec.major);
  const out: UnifiedFinding[] = [];
  const drift = (
    field: string,
    pointer: string,
    mine: string,
    theirs: string,
  ) =>
    out.push(
      finding(
        `drift-${column.pointer}-${spec.term_id}-${field}`,
        "warning",
        copy.drift(name, field, mine, term, version, theirs),
        pointer,
      ),
    );
  if (
    column.logicalType !== null &&
    spec.logical_type !== null &&
    !sameText(column.logicalType, spec.logical_type)
  )
    drift(
      "logicalType",
      `${column.pointer}/logicalType`,
      column.logicalType,
      spec.logical_type,
    );
  if (
    column.format !== null &&
    spec.format !== null &&
    column.format.trim() !== spec.format.trim()
  )
    drift(
      "format",
      `${column.pointer}/logicalTypeOptions/format`,
      column.format,
      spec.format,
    );
  if (
    column.classification !== null &&
    spec.classification !== null &&
    !sameText(column.classification, spec.classification)
  )
    drift(
      "classification",
      `${column.pointer}/classification`,
      column.classification,
      spec.classification,
    );
  if (
    column.allowedValues !== null &&
    spec.allowed_values !== null &&
    !sameSet(column.allowedValues, spec.allowed_values)
  )
    drift(
      "allowed values",
      allowedValuesPointer(model, column),
      listText(column.allowedValues),
      listText(spec.allowed_values),
    );
  return out;
}

/**
 * Per linked column: the binding-state warnings (Proposed, deprecated, not available, outside the
 * contract's folders) and the drift from the pinned term version (PICK-05, PICK-07). A binding
 * without an answer yet gives nothing.
 */
export function bindingFindings(
  model: DocumentModel,
  specs: readonly BindingSpec[],
): UnifiedFinding[] {
  const byKey = new Map(
    specs.map((spec) => [
      bindingKey({ termId: spec.term_id, major: spec.major }),
      spec,
    ]),
  );
  const out: UnifiedFinding[] = [];
  for (const column of model.columns) {
    const name = column.name ?? copy.unnamed;
    for (const binding of column.bindings) {
      const spec = byKey.get(bindingKey(binding));
      if (!spec) continue;
      const id = `${column.pointer}-${bindingKey(binding)}`;
      const at = namePointer(column);
      if (spec.status === "not_available") {
        // Unknown, hidden and never-approved terms answer alike: no term detail (T-21-23).
        out.push(
          finding(`unavailable-${id}`, "warning", copy.notAvailable(name), at),
        );
        continue;
      }
      const term = spec.name ?? copy.unnamed;
      if (spec.status === "outside_chain") {
        out.push(
          finding(
            `outside-${id}`,
            "warning",
            copy.outsideChain(name, term),
            at,
          ),
        );
        continue;
      }
      if (spec.state === "proposed")
        out.push(
          finding(`proposed-${id}`, "warning", copy.proposed(name, term), at),
        );
      else if (spec.state === "deprecated")
        out.push(
          finding(
            `deprecated-${id}`,
            "warning",
            copy.deprecated(name, term),
            at,
          ),
        );
      out.push(...driftFindings(model, column, spec));
    }
  }
  return out;
}

/** The info rows that say a capped request left columns or bindings unchecked (never a silent cut). */
export function cappedFindings(request: HintRequest | null): UnifiedFinding[] {
  const out: UnifiedFinding[] = [];
  if (request?.columnsCapped)
    out.push(
      finding(
        "capped-columns",
        "info",
        copy.cappedColumns(MAX_MATCH_COLUMNS),
        null,
      ),
    );
  if (request?.bindingsCapped)
    out.push(
      finding(
        "capped-bindings",
        "info",
        copy.cappedBindings(MAX_TERM_BINDINGS),
        null,
      ),
    );
  return out;
}

/** Every glossary hint for `model` and the term-matches answer, in a stable order. */
export function glossaryFindings(
  model: DocumentModel,
  request: HintRequest | null,
  matches: TermMatches | undefined,
): UnifiedFinding[] {
  return [
    ...lookAlikeFindings(model, matches),
    ...bindingFindings(model, matches?.bindings ?? []),
    ...cappedFindings(request),
  ];
}
