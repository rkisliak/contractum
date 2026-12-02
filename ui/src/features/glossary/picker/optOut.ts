// "Mark intentionally not bound" (MAND-04): the opt-out marker a column carries when its author
// decides it needs no glossary term. The marker is one `customProperties` entry, inserted with one
// byte-faithful edit (columnEdit's rules: one insertion, never a re-serialised buffer, refused
// unless the result parses to the old document plus exactly the entry). The server reads the same
// property and value (dc_odcs OPT_OUT_PROPERTY and OPT_OUT_VALUE) and decides what blocks.
import type { DocumentLanguage } from "@/features/editor/pointerMap";
import type { UnifiedFinding } from "@/features/contracts/report";
import {
  appendCustomPropertyEdit,
  type EditRefusal,
  type TextEdit,
} from "./columnEdit";

export const OPT_OUT_PROPERTY = "glossaryBinding";
export const OPT_OUT_VALUE = "intentionallyUnbound";
/** The longest reason the dialog accepts. */
export const OPT_OUT_REASON_MAX = 500;

/** The platform findings that offer the opt-out: a column that should be bound and is not. */
const OPT_OUT_RULES = new Set([
  "glossary-binding-required",
  "glossary-binding-suggested",
]);

/** Whether the finding offers "Mark intentionally not bound" (it names a column pointer). */
export function offersOptOut(finding: UnifiedFinding): boolean {
  return (
    finding.ruleKey !== null &&
    OPT_OUT_RULES.has(finding.ruleKey) &&
    finding.pointer !== null &&
    finding.pointer !== ""
  );
}

/**
 * The browser's look-alike hints without the ones a server finding already names: a
 * glossary-binding-required or -suggested finding for a column replaces the local
 * "looks like a term" marker on the same column (`<pointer>/name`), so it is not shown twice.
 */
export function withoutDuplicateHints(
  hints: UnifiedFinding[],
  findings: UnifiedFinding[],
): UnifiedFinding[] {
  const named = new Set(
    findings
      .filter(offersOptOut)
      .map((finding) => `${finding.pointer ?? ""}/name`),
  );
  if (named.size === 0) return hints;
  return hints.filter(
    (hint) =>
      !(
        hint.id.startsWith("glossary-look-alike-") &&
        hint.pointer !== null &&
        named.has(hint.pointer)
      ),
  );
}

/** The one edit that marks the column at `pointer` intentionally not bound, with `reason`. */
export function optOutEdit(
  text: string,
  language: DocumentLanguage,
  pointer: string,
  reason: string,
): TextEdit | EditRefusal {
  return appendCustomPropertyEdit(text, language, pointer, {
    property: OPT_OUT_PROPERTY,
    value: OPT_OUT_VALUE,
    description: reason.trim(),
  });
}
