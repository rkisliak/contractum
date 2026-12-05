// The UI's copy of the glossary binding rule of `dc_odcs.terms.parse_term_binding_url`: a column is
// bound to a term when an `authoritativeDefinitions[].url` of a schema property is exactly
// `[http(s)://authority]/api/v1/glossary/terms/<uuid>/versions/<major>` (at most one trailing
// slash, nothing else). The link `type` is never read. `termBindings.golden.json` is a byte copy of
// the server's golden corpus (checked by tests/repo/test_term_binding_corpus_sync.py), so the editor
// and the server always agree on what a binding is.

export const TERM_BINDING_PATH = "/api/v1/glossary/terms/";
export const MAX_TERM_BINDINGS = 1000;
export const MAX_TERM_MAJOR = 999999;
/** The longest URL the pattern looks at: a longer string is a plain link, never read. */
export const MAX_BINDING_URL_CHARS = 2048;

export type TermBindingRef = { termId: string; major: number };

const UUID =
  "[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}";

// Anchored on the whole string (no `m` flag, so `$` is the end of the input only).
const TERM_BINDING_URL = new RegExp(
  String.raw`^(?:https?://[^/?#\s]+)?` +
    // A constant with no regular expression syntax in it: "/" needs no escaping here.
    TERM_BINDING_PATH +
    "(" +
    UUID +
    String.raw`)/versions/([1-9]\d{0,5})/?$`,
);

/** The term and major a binding URL pins (term id lowercased), or null for any other link. */
export function parseTermBindingUrl(url: string): TermBindingRef | null {
  if (url.length > MAX_BINDING_URL_CHARS) return null;
  const found = TERM_BINDING_URL.exec(url);
  const termId = found?.[1];
  const major = found?.[2];
  if (termId === undefined || major === undefined) return null;
  return { termId: termId.toLowerCase(), major: Number(major) };
}
