// The Glossary screens' words, taken verbatim from the approved copy table. Screens read them
// from here, so a wording change is one edit and the tests assert the same strings.

export const glossaryCopy = {
  title: "Glossary",
  description:
    "The agreed meaning, type and classification of business terms you can see.",
  searchLabel: "Search terms",
  tableCaption: "Terms",
  termColumn: "Term",
  stateColumn: "State",
  loadMore: "Load more terms",
  loadingMore: "Loading more terms…",
  loadingList: "terms",
  loadingTerm: "term",
  emptyHeading: "No terms yet",
  emptyBodyProposer:
    "Propose the first term, or import a list from a CSV or JSON file.",
  emptyBodyReader: "Approved terms from the folders you can see appear here.",
  noMatchHeading: "No terms match these filters.",
  noMatchBody: "Check the spelling, try a synonym, or clear the filters.",
  clearFilters: "Clear filters",
  meaningCard: "Meaning",
  /** NotFound reads "Back to the glossary". */
  backLabel: "the glossary",
  matchedSynonym: (value: string) => `Matched synonym “${value}”`,
  matchedAbbreviation: (value: string) => `Matched abbreviation “${value}”`,
} as const;

/** The term states the API returns, as the UI names them. */
const STATE_LABELS: Record<string, string> = {
  approved: "Approved",
  proposed: "Proposed",
  deprecated: "Deprecated",
  rejected: "Rejected",
  withdrawn: "Withdrawn",
};

/** A state's label; an unknown future state reads in sentence case rather than as a raw id. */
export function termStateLabel(state: string): string {
  return (
    STATE_LABELS[state] ??
    state.charAt(0).toUpperCase() + state.slice(1).replaceAll("_", " ")
  );
}
