// Monaco completion and hover for the draft editor's glossary (Phase 21, D-03, PICK-03).
//
// - suggest: while the cursor is in the value of a column's `name`, the typed prefix (at least two
//   characters) is searched in the term list (cached per prefix); each suggestion writes the term's snake_case column
//   name over the prefix, and accepting it selects the term in the Glossary panel, where Link is one
//   click. Nothing else is written.
// - hover: on a linked column's name, the pinned term's name, version, state and meaning; on an
//   unlinked look-alike, the matched term's meaning preview. Hover reads only the cached
//   term-matches answer, never the network.
//
// Every text is plain: the editor seam escapes it as Markdown without HTML (T-21-24).
import { findNodeAtLocation } from "jsonc-parser";
import { isScalar, Scalar } from "yaml";
import type { GlossaryTermListItem } from "@/api/types";
import type {
  EditorAssist,
  EditorSuggestion,
} from "@/features/editor/CodeEditor";
import { SUGGESTION_MIN_CHARS } from "../api";
import { glossaryCopy } from "../copy";
import { snakeCaseColumnName } from "../odcs";
import type { DocumentModel, SchemaColumn, SourceRange } from "./documentModel";
import { bindingKey, matchesByColumn, type TermMatches } from "./glossaryHints";

const copy = glossaryCopy.picker.hints;

export type GlossaryAssistOptions = {
  /** The document model of `text` (null when it does not parse). */
  getModel: (text: string) => DocumentModel | null;
  /** The last term-matches answer, for hover. */
  getMatches: () => TermMatches | undefined;
  /** The terms matching a column-name prefix (cached per prefix). */
  fetchTerms: (q: string) => Promise<GlossaryTermListItem[]>;
  /** A suggestion was accepted: select this term in the Glossary panel. */
  onPick: (termId: string) => void;
};

/** The range of the characters of a column's `name` value (quotes excluded), or null. */
export function nameValueRange(column: SchemaColumn): SourceRange | null {
  const source = column.source;
  if (source.language === "json") {
    const node = findNodeAtLocation(source.node, ["name"]);
    if (node?.type !== "string") return null;
    return { start: node.offset + 1, end: node.offset + node.length - 1 };
  }
  const node: unknown = source.node.get("name", true);
  if (!isScalar(node) || !node.range) return null;
  const [start, end] = node.range;
  const quoted =
    node.type === Scalar.QUOTE_DOUBLE || node.type === Scalar.QUOTE_SINGLE;
  return quoted ? { start: start + 1, end: end - 1 } : { start, end };
}

/** The column whose `name` value holds `offset` (its end included, where typing happens). */
export function columnNameAt(
  model: DocumentModel,
  offset: number,
): { column: SchemaColumn; range: SourceRange } | null {
  for (const column of model.columns) {
    const range = nameValueRange(column);
    if (range && range.start <= offset && offset <= range.end)
      return { column, range };
  }
  return null;
}

function suggestionOf(
  term: GlossaryTermListItem,
  typed: string,
  replace: { offset: number; length: number },
  onPick: (termId: string) => void,
): EditorSuggestion {
  const detail = [term.logical_type, term.format, term.classification]
    .filter((part): part is string => part !== null && part !== "")
    .join(" · ");
  return {
    label: term.name,
    insertText: snakeCaseColumnName(term.name),
    detail: term.state === "proposed" ? `${detail} · proposed` : detail,
    documentation: term.meaning_preview,
    // The list matched synonyms and abbreviations too; keep every term the search returned.
    filterText: typed,
    replace,
    onAccept: () => {
      onPick(term.id);
    },
  };
}

function hoverText(
  column: SchemaColumn,
  matches: TermMatches | undefined,
): string | null {
  if (!matches) return null;
  const binding = column.bindings[0];
  if (binding) {
    const spec = matches.bindings.find(
      (entry) =>
        bindingKey({ termId: entry.term_id, major: entry.major }) ===
        bindingKey(binding),
    );
    if (!spec) return null;
    if (spec.status === "not_available") return copy.hoverNotAvailable;
    const name = spec.name ?? copy.unnamed;
    if (spec.status === "outside_chain") return copy.hoverOutside(name);
    return copy.hoverBound(
      name,
      spec.version ?? String(spec.major),
      spec.state ?? "",
      spec.meaning ?? "",
    );
  }
  if (column.name === null) return null;
  const term = matchesByColumn(matches).get(column.name)?.terms[0];
  return term
    ? copy.hoverLookAlike(
        term.name,
        term.state,
        term.matched_on,
        term.meaning_preview,
      )
    : null;
}

export function createGlossaryAssist({
  getModel,
  getMatches,
  fetchTerms,
  onPick,
}: GlossaryAssistOptions): EditorAssist {
  return {
    async suggest(text, offset) {
      const model = getModel(text);
      const at = model ? columnNameAt(model, offset) : null;
      if (!at) return [];
      const prefix = text.slice(at.range.start, offset);
      if (prefix.trim().length < SUGGESTION_MIN_CHARS) return [];
      const terms = await fetchTerms(prefix.trim());
      const replace = { offset: at.range.start, length: prefix.length };
      return terms.map((term) => suggestionOf(term, prefix, replace, onPick));
    },
    hover(text, offset) {
      const model = getModel(text);
      const at = model ? columnNameAt(model, offset) : null;
      return Promise.resolve(at ? hoverText(at.column, getMatches()) : null);
    },
  };
}
