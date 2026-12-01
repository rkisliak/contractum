// The Glossary screens' words, taken verbatim from the approved copy table. Screens read them
// from here, so a wording change is one edit and the tests assert the same strings.

export const glossaryCopy = {
  title: "Glossary",
  description:
    "The agreed meaning, type and classification of business terms you can see.",
  searchLabel: "Search terms",
  /** The toolbar's search landmark (the shell has its own). */
  toolbarLabel: "Search and filter terms",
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
  typeColumn: "Type",
  classificationColumn: "Classification",
  scopeColumn: "Scope",
  /** Root is the whole company. */
  companyWide: "Company-wide",
  version: (value: string) => `Version ${value}`,
  pii: "PII",
  reviewOverdue: "Review overdue",
  filters: {
    state: "State",
    classification: "Classification",
    pii: "PII",
    scope: "Scope",
    owner: "Owner",
    anyState: "Any state",
    anyClassification: "Any classification",
    piiAny: "PII or not",
    piiOnly: "PII only",
    piiNone: "No PII",
    anyFolder: "Any folder",
    anyone: "Anyone",
    /** The phone button: "Filters", or "Filters (2)" with two filters set. */
    button: (count: number) =>
      count > 0 ? `Filters (${String(count)})` : "Filters",
    drawerTitle: "Filters",
    showResults: "Show results",
  },
  alphabet: {
    all: "All",
    /** Names whose first letter is not A to Z. */
    other: "#",
  },
} as const;

/** The classifications, lowest to highest, as the UI names them. */
export const CLASSIFICATIONS = [
  "public",
  "internal",
  "confidential",
  "restricted",
] as const;
export type Classification = (typeof CLASSIFICATIONS)[number];

const CLASSIFICATION_LABELS: Record<Classification, string> = {
  public: "Public",
  internal: "Internal",
  confidential: "Confidential",
  restricted: "Restricted",
};

/** A classification's label; an unknown future level reads in sentence case. */
export function classificationLabel(value: string): string {
  return value in CLASSIFICATION_LABELS
    ? CLASSIFICATION_LABELS[value as Classification]
    : sentenceCase(value);
}

function sentenceCase(value: string): string {
  return value.charAt(0).toUpperCase() + value.slice(1).replaceAll("_", " ");
}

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
  return STATE_LABELS[state] ?? sentenceCase(state);
}
