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
  term: {
    tabsLabel: "Term sections",
    overviewTab: "Overview",
    versionsTab: "Versions",
    historyTab: "History",
    /** The fact row under the title: "Owner Ada · acme/payments · Review by 30 Nov 2027". */
    ownerFact: (name: string) => `Owner ${name}`,
    reviewByFact: (date: string) => `Review by ${date}`,
    pendingTitle: "A change to this term is waiting for review",
    pendingBody: (version: string, name: string, date: string) =>
      `Version ${version} proposed by ${name} on ${date}.`,
    openProposal: "Open proposal",
    overdueTitle: (date: string) => `Review overdue since ${date}`,
    overdueBody:
      "The term stays usable. Check that it is still right, then confirm it or propose a change.",
    deprecatedTitle: "This term is deprecated",
    deprecatedBody:
      "Contracts that already use it keep resolving. Do not use it for new columns.",
  },
  overview: {
    meaningCard: "Meaning",
    synonyms: "Synonyms",
    examples: "Examples (made-up values)",
    odcsCard: "ODCS column",
    odcsVersion: "ODCS version",
    copyYaml: "Copy YAML",
    yamlCopied: "YAML copied",
    specCard: "Technical spec",
    logicalType: "Logical type",
    format: "Format",
    allowedValues: "Allowed values",
    unit: "Unit",
    governanceCard: "Governance",
    classification: "Classification",
    pii: "Personal data (PII)",
    yes: "Yes",
    no: "No",
    owner: "Owner",
    scope: "Scope",
    reviewBy: "Review by",
    approvedBy: "Approved by",
    relatedCard: "Related terms",
  },
  versions: {
    caption: "Versions",
    loading: "versions",
    version: "Version",
    change: "Change",
    state: "State",
    proposedBy: "Proposed by",
    decidedBy: "Decided by",
    date: "Date",
    /** Line 2 of a rejected row. */
    reason: (text: string) => `Reason: ${text}`,
    /** A rejected or withdrawn proposal never got its number: name what it changed. */
    basedOn: (version: string) => `Based on ${version}`,
    basedOnEarlier: "Based on an earlier version",
    firstProposal: "First proposal",
    loadMore: "Load more versions",
    loadingMore: "Loading more versions…",
    compareLabel: "Compare two versions",
    from: "From",
    to: "To",
    compare: "Compare versions",
    sameVersion: "Choose two different versions.",
    notLoaded:
      "A version in this comparison is further down the list. Load more versions to see it.",
  },
  diff: {
    caption: (from: string, to: string) => `Changes from ${from} to ${to}`,
    field: "Field",
    before: "Before",
    after: "After",
    noChanges: "These versions have the same content.",
    notSet: "Not set",
    relatedHidden: "Term not available",
  },
  history: {
    caption: "History",
    loading: "history",
    when: "When",
    who: "Who",
    action: "Action",
    details: "Details",
    loadMore: "Load more history",
    loadingMore: "Loading more history…",
    /** The field names a change touched: "Changed: Synonyms, Format". */
    changedFields: (fields: string) => `Changed: ${fields}`,
    replacedBy: "Open the replacing term",
    emptyHeading: "No history yet",
    emptyBody: "Changes to this term appear here.",
    notAvailable: "The history of this term",
  },
} as const;

/** One line per classification level: what it means for who may see the data. */
export const CLASSIFICATION_MEANINGS: Record<Classification, string> = {
  public: "Anyone, inside or outside the company.",
  internal: "Anyone in the company.",
  confidential: "Only people with a business need.",
  restricted: "A small named group; exposure causes serious harm.",
};

/** The term fields in form order, as TermDiff and the history name them. */
export const TERM_FIELD_LABELS = {
  name: "Name",
  meaning: "Meaning",
  synonyms: "Synonyms",
  examples: "Examples",
  logical_type: "Logical type",
  format: "Format",
  allowed_values: "Allowed values",
  unit: "Unit",
  classification: "Classification",
  pii: "Personal data (PII)",
  owner: "Owner",
  related_term_ids: "Related terms",
} as const;

/** A field name from the API in words; an unknown one reads in sentence case. */
export function termFieldLabel(field: string): string {
  if (field === "owner_type" || field === "owner_id")
    return TERM_FIELD_LABELS.owner;
  return field in TERM_FIELD_LABELS
    ? TERM_FIELD_LABELS[field as keyof typeof TERM_FIELD_LABELS]
    : sentenceCase(field);
}

/** History actions as the History tab names them. */
const ACTION_LABELS: Record<string, string> = {
  "glossary_term.proposed": "Term proposed",
  "glossary_term.version_proposed": "Change proposed",
  "glossary_term.version_approved": "Version approved",
  "glossary_term.version_rejected": "Proposal rejected",
  "glossary_term.proposal_withdrawn": "Proposal withdrawn",
  "glossary_term.deprecated": "Term deprecated",
  "glossary_term.review_confirmed": "Confirmed still valid",
  "glossary_import.completed": "Imported",
};

/** An action's label; an unknown future action reads as its words, never a raw dotted id. */
export function historyActionLabel(action: string): string {
  return (
    ACTION_LABELS[action] ?? sentenceCase(action.split(".").at(-1) ?? action)
  );
}

const dayFormat = new Intl.DateTimeFormat("en-GB", {
  dateStyle: "medium",
  timeZone: "UTC",
});

/** "30 Nov 2026": a review date or the day of a timestamp, in UTC so a date never shifts. */
export function formatDay(value: string): string {
  const date = new Date(
    /^\d{4}-\d{2}-\d{2}$/.test(value) ? `${value}T00:00:00Z` : value,
  );
  return Number.isNaN(date.getTime()) ? value : dayFormat.format(date);
}

/** Today as YYYY-MM-DD in UTC, the form of a review date. */
export function todayIso(now: Date = new Date()): string {
  return now.toISOString().slice(0, 10);
}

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
