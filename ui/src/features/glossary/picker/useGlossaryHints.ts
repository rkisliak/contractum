// The draft editor's glossary hints: the buffer is parsed after the author pauses typing (no request
// per keystroke), the distinct unlinked column names and bindings go to `POST /glossary/term-matches`
// (capped, T-21-25), and the answer becomes warning rows for the editor markers and the findings
// panel. A buffer that does not parse sends nothing and keeps the last hints.
import { useMemo, useState } from "react";
import type { DocumentLanguage } from "@/features/editor/pointerMap";
import type { UnifiedFinding } from "@/features/contracts/report";
import { useTermMatches } from "../api";
import { useDebouncedValue } from "../TermForm";
import { parseDocumentModel, type DocumentModel } from "./documentModel";
import {
  glossaryFindings,
  hintRequest,
  type TermMatches,
} from "./glossaryHints";

/** The pause after the last keystroke before the hints are computed again. */
export const HINT_DEBOUNCE_MS = 600;

export type GlossaryHints = {
  findings: UnifiedFinding[];
  /** The last term-matches answer (undefined before the first one). */
  matches: TermMatches | undefined;
  /** The last buffer that parsed; the findings' pointers refer to its text. */
  model: DocumentModel | null;
};

/**
 * Glossary hints for `text`. `folderId` is the contract's folder; pass null to ask nothing (the
 * folder is unknown, or the caller may not read the folder's approved terms).
 */
export function useGlossaryHints(
  text: string,
  language: DocumentLanguage,
  folderId: string | null,
): GlossaryHints {
  const debounced = useDebouncedValue(text, HINT_DEBOUNCE_MS);
  const parsed = useMemo(
    () => (folderId === null ? null : parseDocumentModel(debounced, language)),
    [debounced, language, folderId],
  );
  // The last model that parsed: an unparsable buffer keeps the previous hints.
  const [model, setModel] = useState<DocumentModel | null>(null);
  if (parsed !== null && parsed !== model) setModel(parsed);
  const request = useMemo(
    () => (model && folderId !== null ? hintRequest(model, folderId) : null),
    [model, folderId],
  );
  const answer = useTermMatches(request?.body ?? null);
  const matches = request === null ? undefined : answer.data;
  const findings = useMemo(
    () =>
      model && folderId !== null
        ? glossaryFindings(model, request, matches)
        : [],
    [model, folderId, request, matches],
  );
  return { findings, matches, model: folderId === null ? null : model };
}
