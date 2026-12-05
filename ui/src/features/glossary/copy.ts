// The Glossary screens' words, taken verbatim from the approved copy table. Screens read them
// from here, so a wording change is one edit and the tests assert the same strings.

/** "1 row", "3 rows". */
function rows(count: number): string {
  return `${String(count)} ${count === 1 ? "row" : "rows"}`;
}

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
  form: {
    newTitle: "Propose a term",
    changeTitle: (name: string) => `Propose a change to ${name}`,
    proposeTerm: "Propose term",
    proposeChange: "Propose change",
    meaningCard: "Meaning",
    specCard: "Technical spec",
    governanceCard: "Governance",
    previewCard: "ODCS column preview",
    previewHelper:
      "This is what the field picker inserts into a contract once the term is approved.",
    name: "Name",
    nameHelper: "The business name, as people say it. Example: Customer ID.",
    meaning: "Meaning",
    meaningHelper:
      "Plain language a new colleague understands. Say what it is, not how it is stored.",
    /** The live counter under the meaning: "12 / 2,000". */
    meaningCount: (count: number, max: number) =>
      `${count.toLocaleString("en-GB")} / ${max.toLocaleString("en-GB")}`,
    synonyms: "Synonyms",
    synonymsHelper: "Other names people use. Press Enter after each.",
    synonymItem: "synonym",
    examples: "Examples",
    examplesHelper:
      "Made-up sample values only. Never paste real customer data.",
    exampleItem: "example",
    logicalType: "Logical type",
    logicalTypePlaceholder: "Choose a type",
    format: "Format",
    formatHelper: "For example email, uuid or yyyy-MM-dd.",
    allowedValues: "Allowed values",
    allowedValuesHelper: "Leave empty when any value of the type is allowed.",
    allowedValueItem: "allowed value",
    unit: "Unit",
    unitHelper: "For example EUR, kg or seconds.",
    scope: "Scope folder",
    scopePlaceholder: "Choose a folder",
    scopeHelper:
      "Who can see and use this term, and whose data stewards approve it. Root means company-wide.",
    classification: "Classification",
    pii: "Personal data (PII)",
    piiHelper:
      "Yes when the value can identify a person, alone or combined with other data.",
    yes: "Yes",
    no: "No",
    owner: "Owner",
    ownerHelper: "The person or group who answers questions about this term.",
    related: "Related terms",
    relatedHelper: "Approved terms you can see. Type at least 2 letters.",
    relatedItem: "related term",
    relatedSearching: "Searching terms…",
    relatedNoMatch: "No approved terms match.",
    relatedNarrow: (shown: number) =>
      `Showing the first ${String(shown)} matches. Type more to narrow the list.`,
    reviewBy: "Review by",
    reviewByText:
      "Set when the term is approved: 12 months later by default. The approver can choose another date.",
    submitNew: "Submit for review",
    submitChange: "Submit change for review",
    submitPromote: "Promote to proposed term",
    submitting: "Submitting…",
    discard: "Discard proposal",
    backToTerm: "Back to term",
    /** The failed-submit summary: "Fix 6 fields to submit". */
    fixFields: (count: number) =>
      `Fix ${String(count)} ${count === 1 ? "field" : "fields"} to submit`,
    submitted: (name: string) => `${name} submitted for review`,
    promoted: (name: string) =>
      `${name} proposed from the candidate and waiting for approval`,
    leaveTitle: "Leave without submitting?",
    leaveBody: "Your changes are not saved.",
    keepEditing: "Keep editing",
    leavePage: "Leave page",
    notAvailableNew: "Proposing glossary terms",
    notAvailableChange: "Proposing a change to this term",
    errors: {
      name: "Enter the name of the term.",
      meaning: "Enter what the term means.",
      logicalType: "Choose a logical type.",
      scope: "Choose the folder the term belongs to.",
      classification: "Choose a classification.",
      pii: "Choose whether the term holds personal data.",
      owner: "Choose the person or group who owns the term.",
      duplicate: (value: string) => `“${value}” is already in the list.`,
      tooMany: (max: number) => `You can add up to ${String(max)}.`,
      tooLong: (max: number) => `Use at most ${String(max)} characters.`,
      nameTaken: (scope: string) =>
        `An approved term in ${scope} already uses this name. Choose another name, or propose a change to that term.`,
    },
    similarTitle: "Similar terms already exist",
    similarReason: {
      same_name: (scope: string) => `Same name in ${scope}`,
      synonym_of: (name: string) => `Synonym of ${name}`,
      similar_to: "Similar name",
    },
    /** The change hint: "Expected: breaking change, new version 3.0, because the logical type changed." */
    changeHint: (change: string, version: string, reasons: string | null) => {
      const kind = change === "breaking" ? "breaking" : "minor";
      const because = reasons === null ? "" : `, because ${reasons}`;
      return `Expected: ${kind} change, new version ${version}${because}.`;
    },
    loweredHint: "Only a Global admin can approve a lower classification.",
  },
  candidates: {
    navLabel: "Candidates",
    title: "Candidate terms",
    description:
      "Column names that recur across contracts and uploads you can read. A candidate is never an active term until a steward promotes it.",
    toolbarLabel: "Filter candidates",
    stateLabel: "State",
    states: {
      open: "Open",
      dismissed: "Dismissed",
      promoted: "Promoted",
      merged: "Merged",
    },
    search: "Search candidates",
    caption: "Candidate terms",
    candidate: "Candidate",
    inferredType: "Inferred type",
    sampleKeys: "Sample keys",
    state: "State",
    noType: "Not set",
    loading: "candidates",
    loadMore: "Show more candidates",
    loadingMore: "Loading more candidates…",
    emptyHeading: {
      open: "No open candidates",
      dismissed: "No dismissed candidates",
      promoted: "No promoted candidates",
      merged: "No merged candidates",
    },
    emptyBody:
      "A candidate appears when at least two contracts or uploads you can read share a column name and type.",
    noMatchHeading: (q: string) => `No candidates match “${q}”`,
    noMatchBody: "Check the spelling, or search for part of a column name.",
    clearSearch: "Clear search",
    // The evidence page.
    loadingCandidate: "candidate",
    backLabel: "the candidates",
    factsCard: "About this candidate",
    keys: "Matching keys",
    scope: "Organization",
    evidenceCard: "Evidence",
    evidenceCaption: "Columns behind this candidate",
    evidenceNote:
      "Only columns of contracts and uploads you can read are listed, up to 50.",
    column: "Column",
    type: "Type",
    source: "Source",
    folder: "Folder",
    fromContract: "Contract",
    fromUpload: "Upload",
    openContract: "Open contract",
    openContractFor: (column: string) => ` for column ${column}`,
    table: (name: string) => `Table ${name}`,
    noEvidence: "No evidence you can read is left for this candidate.",
  },
  candidateSource: {
    action: "Upload source",
    title: "Upload candidate source",
    intro:
      "Upload a catalog export, a CSV or a JSON list of columns. Only table, column and type are kept; nothing becomes a term until a steward promotes it.",
    folder: "Folder",
    folderHelper:
      "The columns count as evidence of this folder, for the stewards of its Organization.",
    folderRequired: "Choose the folder the columns belong to.",
    file: "Catalog export, CSV or JSON file",
    fileHelper:
      "A contractum catalog export, a JSON array of table, column and type, or a CSV with the header table,column,type.",
    fileRequired: "Choose a file to check.",
    /** The browser-side cap, before anything is sent. */
    tooLarge: (limit: string) =>
      `This file is larger than ${limit}, the upload limit. Split it into smaller files.`,
    checking: "Checking…",
    close: "Close upload",
    chooseAnother: "Choose another file",
    /** "40 rows · 38 ready · 2 rows with errors". */
    summary: (total: number, ready: number, errors: number) =>
      `${rows(total)} · ${String(ready)} ready · ${rows(errors)} with errors`,
    errorsCaption: "Rows with errors",
    row: "Row",
    field: "Field",
    problem: "Problem",
    wholeRow: "Whole row",
    fixRows: (count: number) =>
      `Fix the ${rows(count)} in your file, then check it again.`,
    nothingReady: "The file holds no columns to upload.",
    upload: "Upload",
    uploading: "Uploading…",
    uploaded: "Source uploaded",
    uploadedBody: "Candidates from it appear after the next detection pass.",
    unreadable:
      "This file could not be read. Use a UTF-8 catalog export, CSV with a header row, or JSON array.",
  },
  candidateActions: {
    actionsLabel: "Candidate actions",
    /** Why the actions are off for a caller who sees the candidate but may not curate it. */
    noAuthority:
      "Only stewards of this Organization can act on this candidate.",
    closed: {
      dismissed: "This candidate was dismissed and stays dismissed.",
      merged: "This candidate was merged into another candidate.",
      promoted: "This candidate was promoted to a proposed term.",
    },
    openPromotedTerm: "Open the proposed term",
    openMergeTarget: "Open the candidate it was merged into",
    // Fix meaning (an inline card).
    meaningCard: "Meaning",
    meaningNote:
      "Fix the name, definition and type here before you promote the candidate. Nothing is published.",
    name: "Name",
    definition: "Definition",
    logicalType: "Logical type",
    logicalTypePlaceholder: "Not set",
    notSet: "Not set",
    editMeaning: "Fix meaning",
    saveMeaning: "Save meaning",
    savingMeaning: "Saving…",
    cancelMeaning: "Cancel",
    meaningSaved: "Meaning saved",
    // Merge into.
    merge: "Merge into…",
    mergeTitle: (label: string) => `Merge ${label} into another candidate`,
    mergeIntro:
      "The other candidate takes this candidate's columns. This candidate closes and no longer shows in the list.",
    mergeSearch: "Search open candidates",
    mergeHelper:
      "Only open candidates of the same Organization can take the columns.",
    mergeResults: "Open candidates",
    mergeSearching: "Searching…",
    mergeNoMatch: "No other open candidate matches.",
    mergeRequired: "Choose the candidate to merge into.",
    mergeConfirm: "Merge",
    merging: "Merging…",
    keepCandidate: "Keep candidate",
    merged: (label: string) => `Merged into ${label}`,
    // Dismiss.
    dismiss: "Dismiss",
    dismissTitle: (label: string) => `Dismiss ${label}?`,
    reason: "Reason",
    dismissIntro:
      "A dismissed candidate stays dismissed: the same columns never bring it back as a new candidate.",
    reasonHelper:
      "Tell the other stewards why this is not a term. 500 characters at most.",
    reasonRequired: "Give a reason for dismissing the candidate.",
    dismissConfirm: "Dismiss candidate",
    dismissing: "Dismissing…",
    dismissed: (label: string) => `${label} dismissed`,
    // Promote.
    promote: "Promote…",
    promoteTitle: (label: string) => `Promote ${label} to a proposed term`,
    promoteIntro:
      "The new term starts as a proposal. It still needs an approver before anyone can bind it, and the candidate's columns are not bound to it.",
  },
  review: {
    navLabel: "Review queue",
    /** The word after the nav count: the link reads "Review queue, 3 waiting". */
    navUnit: "waiting",
    title: "Review queue",
    description:
      "Proposals you can approve. Your own proposals appear only if you are a Global admin.",
    caption: "Proposals waiting for review",
    loading: "review queue",
    proposal: "Proposal",
    change: "Change",
    flags: "Flags",
    scope: "Scope",
    proposedBy: "Proposed by",
    waitingSince: "Waiting since",
    newTerm: "New term",
    changeTo: (version: string) => `Change to version ${version}`,
    loadMore: "Load more proposals",
    loadingMore: "Loading more proposals…",
    emptyHeading: "Nothing to review",
    emptyBody:
      "Proposals in your folders appear here when someone submits one.",
    pageTitle: (name: string) => `Review ${name}`,
    loadingProposal: "proposal",
    approve: "Approve version",
    approveFlagged: "Approve and flag",
    approving: "Approving…",
    reject: "Reject proposal",
    rejecting: "Rejecting…",
    decided: (outcome: string, name: string, date: string) =>
      `This proposal was ${outcome} by ${name} on ${date}.`,
    ownTitle: "You proposed this change",
    ownBody:
      "As a Global admin you can approve it. The approval is flagged in the audit log.",
    ownBlocked:
      "You proposed this change, so another data steward must approve it.",
    downgradeTitle: "This lowers the classification",
    /** "From Confidential to Internal, and PII from yes to no." */
    downgradeChange: (from: string | null, to: string | null, pii: boolean) => {
      const moved = from !== null && to !== null ? `From ${from} to ${to}` : "";
      const subject = moved === "" ? "PII" : ", and PII";
      const personal = pii ? `${subject} from yes to no` : "";
      return `${moved}${personal}.`;
    },
    downgradeRule:
      "Only a Global admin can approve this, and the approval is always flagged in the audit log.",
    downgradeBlocked: "Only a Global admin can approve a lower classification.",
    changesCard: "Changes",
    proposedTermCard: "Proposed term",
    proposalCard: "Proposal",
    proposedOn: "Proposed on",
    computedChange: "Computed change",
    computedBreaking: (reasons: string | null) =>
      reasons === null ? "Breaking change" : `Breaking: ${reasons}`,
    computedMinor: "Minor change",
    computedNew: "New term",
    similarCard: "Similar terms",
    approveTitle: (name: string, version: string) =>
      `Approve ${name} ${version}`,
    changeType: "Change type",
    minorOption: (version: string) => `Minor change (version ${version})`,
    breakingOption: (version: string) => `Breaking change (version ${version})`,
    breakingNote: (reasons: string | null) => {
      const because = reasons === null ? "" : ` because ${reasons}`;
      return `The server classed this as breaking${because}. You can raise a change to breaking, never lower it.`;
    },
    reviewBy: "Review by",
    reviewByHelper: "Default: 12 months from today.",
    reviewByRequired: "Choose the next review date.",
    reviewByPast: "Choose today or a later date.",
    flagged: "This approval is flagged in the audit log.",
    keepReviewing: "Keep reviewing",
    approved: (name: string, version: string) => `${name} ${version} approved`,
    rejectTitle: (name: string, version: string) => `Reject ${name} ${version}`,
    reason: "Reason",
    reasonHelper:
      "The proposer sees this. Say what to change so they can propose again.",
    reasonRequired: "Say why you reject this proposal.",
    keepOpen: "Keep proposal open",
    rejected: "Proposal rejected",
    tokenApprove:
      "Approving needs an interactive sign-in. Access tokens and API keys cannot approve. Sign in to the web app and try again.",
    tokenReject:
      "Rejecting needs an interactive sign-in. Access tokens and API keys cannot reject. Sign in to the web app and try again.",
    alreadyDecided:
      "Someone already decided this proposal. Reload to see the result.",
    reload: "Reload proposal",
    /** "3 days": how long a proposal has waited; the full date is the hover text. */
    waited: (minutes: number) => {
      if (minutes < 60) {
        const n = Math.max(1, minutes);
        return `${String(n)} ${n === 1 ? "minute" : "minutes"}`;
      }
      const hours = Math.floor(minutes / 60);
      if (hours < 24)
        return `${String(hours)} ${hours === 1 ? "hour" : "hours"}`;
      const days = Math.floor(hours / 24);
      return `${String(days)} ${days === 1 ? "day" : "days"}`;
    },
  },
  tabs: {
    label: "Glossary sections",
    terms: "Terms",
    proposals: "My proposals",
    overdue: "Review overdue",
    abbreviations: "Abbreviations",
  },
  importTerms: {
    action: "Import terms",
    more: "More actions",
    title: "Import terms",
    intro: "Every row becomes a proposal. Nothing is approved by import.",
    folder: "Scope folder",
    folderHelper: "Every imported term is proposed in this folder.",
    folderRequired: "Choose the folder to propose the terms in.",
    file: "CSV or JSON file",
    fileRequired: "Choose a CSV or JSON file.",
    templates: "Templates",
    csvTemplate: "Download CSV template",
    jsonTemplate: "Download JSON template",
    check: "Check file",
    checking: "Checking…",
    close: "Close import",
    chooseAnother: "Choose another file",
    /** "3 rows ready · 1 row with errors · 0 rows with warnings". */
    summary: (ready: number, errors: number, warnings: number) =>
      `${rows(ready)} ready · ${rows(errors)} with errors · ${rows(warnings)} with warnings`,
    errorsCaption: "Rows with errors",
    warningsCaption: "Rows with warnings",
    row: "Row",
    termName: "Term name",
    field: "Field",
    problem: "Problem",
    wholeRow: "Whole row",
    similarTerm: "Similar term",
    scope: "Scope",
    fixRows: (count: number) =>
      `Fix the ${rows(count)} in your file, then check it again.`,
    importAction: (count: number) =>
      `Import ${String(count)} ${count === 1 ? "term" : "terms"}`,
    importing: "Importing…",
    imported: (count: number) =>
      `${String(count)} ${count === 1 ? "term" : "terms"} imported as proposals`,
    unreadable:
      "This file could not be read. Use a UTF-8 CSV with a header row, or a JSON array. Download a template to start.",
  },
  abbreviations: {
    description:
      "Search and matching expand these short forms, for example cust to customer. Each Organization can add its own.",
    /** With one Organization the selector is not shown: the description names it. */
    oneOrganization: (org: string) =>
      `You see the built-in list and the list of ${org}.`,
    organization: "Organization",
    search: "Search abbreviations",
    toolbarLabel: "Search abbreviations by Organization",
    caption: "Abbreviations",
    loading: "abbreviations",
    abbreviation: "Abbreviation",
    standsFor: "Stands for",
    source: "Source",
    addedBy: "Added by",
    actions: "Actions",
    builtIn: "Built-in",
    /** The source of a row whose Organization the caller cannot see in the folder list. */
    unknownOrganization: "Organization",
    loadMore: "Load more abbreviations",
    loadingMore: "Loading more abbreviations…",
    emptyHeading: "No abbreviations match",
    emptyBody: "Check the spelling, or search for the full word.",
    clearSearch: "Clear search",
    add: "Add abbreviation",
    adding: "Adding…",
    keepClosed: "Close without adding",
    abbrLabel: "Abbreviation",
    abbrHelper: "As it appears in column names, for example amt.",
    abbrInvalid: "Use 1 to 12 lowercase letters or digits, for example amt.",
    abbrTaken:
      "This abbreviation is already in the built-in list or in this Organization's list.",
    expansionLabel: "Stands for",
    expansionHelper: "The full word, for example amount.",
    expansionInvalid: "Use one word of letters or digits, for example amount.",
    expansionSame: "Use a word that differs from the abbreviation.",
    added: "Abbreviation added",
    addFor: (org: string) => `It applies to the terms of ${org}.`,
    remove: "Remove abbreviation",
    removeFor: (abbr: string) => `Remove abbreviation ${abbr}`,
    removing: "Removing…",
    removeTitle: (abbr: string) => `Remove abbreviation “${abbr}”?`,
    removeBody: (org: string, abbr: string, word: string) =>
      `Search and matching in ${org} stop reading ${abbr} as ${word}.`,
    keep: "Keep abbreviation",
  },
  proposals: {
    caption: "My proposals",
    loading: "proposals",
    term: "Term",
    change: "Change",
    scope: "Scope",
    state: "State",
    updated: "Updated",
    actions: "Actions",
    actionsFor: (name: string) => `Actions for ${name}`,
    reason: (text: string) => `Reason: ${text}`,
    loadMore: "Load more proposals",
    loadingMore: "Loading more proposals…",
    emptyHeading: "No proposals yet",
    emptyBody: "Terms you propose appear here with their review status.",
    withdraw: "Withdraw proposal",
    withdrawing: "Withdrawing…",
    proposeAgain: "Propose again",
    withdrawTitle: (name: string) => `Withdraw the proposal for ${name}?`,
    withdrawBody:
      "It leaves the review queue. You can propose the term again later.",
    keepProposal: "Keep proposal",
    withdrawn: "Proposal withdrawn",
  },
  overdue: {
    description:
      "Terms you own or steward whose review date has passed. They stay usable.",
    caption: "Terms overdue for review",
    loading: "overdue terms",
    term: "Term",
    scope: "Scope",
    owner: "Owner",
    reviewBy: "Review by",
    action: "Action",
    daysOverdue: (days: number) =>
      `${String(days)} ${days === 1 ? "day" : "days"} overdue`,
    loadMore: "Load more terms",
    loadingMore: "Loading more terms…",
    emptyHeading: "No terms overdue",
    emptyBody:
      "Terms you own or steward appear here when their review date passes.",
  },
  confirm: {
    action: "Confirm still valid",
    confirming: "Confirming…",
    title: (name: string) => `Confirm ${name} is still valid?`,
    body: (date: string) =>
      `No new version is created. The next review date becomes ${date}.`,
    keep: "Keep current date",
    confirmed: (name: string, date: string) =>
      `Review date for ${name} moved to ${date}`,
  },
  actions: {
    more: "More actions",
    copyLink: "Copy term link",
    linkCopied: "Term link copied",
    copyFailedTitle:
      "The clipboard is unavailable. Copy the term link from here.",
    deprecate: "Deprecate term",
    deprecating: "Deprecating…",
    deprecateTitle: (name: string) => `Deprecate ${name}?`,
    deprecateBody:
      "Contracts that already use it keep resolving and show a warning. No one can use it for new columns. You cannot undo this.",
    keepTerm: "Keep term",
    deprecated: (name: string) => `${name} deprecated`,
  },
  home: {
    section: "Your glossary tasks",
    updatesCard: "Updates on your proposals",
    approved: (name: string, version: string, by: string, date: string) =>
      `${name} ${version} was approved by ${by} on ${date}.`,
    rejected: (name: string, version: string, reason: string) =>
      `${name} ${version} was rejected: ${reason}`,
    rejectedNoReason: (name: string, version: string) =>
      `${name} ${version} was rejected.`,
    openProposal: "Open proposal",
    dismiss: (name: string) => `Dismiss update for ${name}`,
    seeAllProposals: "See all proposals",
    reviewCard: "Terms waiting for your review",
    /** "Open review queue (12)", capped at 99+. */
    openQueue: (count: string) => `Open review queue (${count})`,
    overdueCard: "Terms overdue for review",
    seeAllOverdue: "See all overdue terms",
    quickLink: "Glossary",
    quickHint: "Search the agreed meaning of business terms.",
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
  /** The Glossary panel in the draft editor (Phase 21 field picker). */
  picker: {
    toggle: "Glossary",
    title: "Glossary",
    close: "Close glossary",
    searchLabel: "Search terms",
    stateLabel: "Term state",
    approved: "Approved",
    proposed: "Proposed",
    resultsLabel: "Matching terms",
    loadingList: "terms",
    loadingTerm: "term",
    loadMore: "Load more terms",
    loadingMore: "Loading more terms…",
    emptyApprovedHeading: "No approved terms match",
    emptyProposedHeading: "No proposed terms match",
    emptyBody: "Check the spelling, try a synonym, or propose the term.",
    chooseHint:
      "Choose a term to read its meaning, then insert its column or link the column under the cursor.",
    back: "Back to results",
    meaning: "Meaning",
    logicalType: "Logical type",
    format: "Format",
    classification: "Classification",
    owner: "Owner",
    allowedValues: "Allowed values",
    unit: "Unit",
    linksVersion: "Links version",
    insert: "Insert column",
    link: "Link to this column",
    /** The column under the cursor that Link writes to. */
    linkTarget: (column: string) => `Column under the cursor: ${column}`,
    inserted: (name: string) =>
      `Inserted the ${name} column. Save the draft to keep it.`,
    linked: (name: string) =>
      `Linked the column to ${name}. Save the draft to keep it.`,
    proposedTitle: "This term is not approved yet",
    proposedBody:
      "A draft may still link to it. Its meaning can change before an approver accepts it.",
    noVersion: "This term has no version you can link.",
    propose: "Propose missing term",
    proposeTitle: "Propose a term",
    /** Editor hints (PICK-03..05, PICK-07): warnings and info rows, never blocking. */
    hints: {
      source: "Glossary",
      heading: "Glossary hints",
      unnamed: "(no name)",
      none: "none",
      lookAlike: (
        column: string,
        term: string,
        matchedOn: "name" | "synonym" | "abbreviation",
        proposed: boolean,
        others: number,
        more: boolean,
      ) => {
        const state = proposed ? " (proposed, not approved yet)" : "";
        let rest = "";
        if (others > 0 || more) {
          const count = more ? "More" : String(others);
          const plural = others === 1 && !more ? "" : "s";
          rest = ` ${count} other term${plural} match too.`;
        }
        return `Column ${column} looks like the glossary term ${term}${state}: it equals the term's ${matchedOn}. Link the column if it means the same.${rest}`;
      },
      drift: (
        column: string,
        field: string,
        mine: string,
        term: string,
        version: string,
        theirs: string,
      ) =>
        `Column ${column} has ${field} ${mine}, but the linked term ${term} (version ${version}) says ${theirs}.`,
      proposed: (column: string, term: string) =>
        `Column ${column} is linked to ${term}, which is not approved yet. Its meaning can change before an approver accepts it.`,
      deprecated: (column: string, term: string) =>
        `Column ${column} is linked to ${term}, which is deprecated. Link a current term instead.`,
      notAvailable: (column: string) =>
        `Column ${column} is linked to a glossary term that is not available to you.`,
      outsideChain: (column: string, term: string) =>
        `Column ${column} is linked to ${term}, which is outside this contract's folder and the folders above it.`,
      cappedColumns: (limit: number) =>
        `Glossary hints checked the first ${String(limit)} column names only. The other columns were not checked.`,
      cappedBindings: (limit: number) =>
        `Glossary hints checked the first ${String(limit)} term links only. The other links were not checked.`,
      hoverBound: (
        term: string,
        version: string,
        state: string,
        meaning: string,
      ) => `${term} · version ${version} · ${state}\n\n${meaning}`,
      hoverOutside: (term: string) =>
        `Linked to ${term}, a term outside this contract's folders.`,
      hoverNotAvailable:
        "Linked to a glossary term that is not available to you.",
      hoverLookAlike: (
        term: string,
        state: string,
        matchedOn: string,
        meaning: string,
      ) =>
        `Looks like ${term} (${state}, equals its ${matchedOn}). Not linked.\n\n${meaning}`,
    },
    refusals: {
      "not-parsed":
        "The draft does not parse as YAML or JSON. Fix the syntax first.",
      "unsupported-api-version":
        "The draft's apiVersion is not v3.1.0 or v3.2.0, so the column shape is unknown.",
      "no-schema":
        "Put the cursor inside a schema object to insert a column there.",
      "flow-style":
        "This part of the draft is written in flow style ({ … }). Use block style to add a column.",
      "already-bound": "This column is already linked to a term.",
      "no-column": "Put the cursor on a column to link it.",
      "unsafe-edit":
        "This edit would change other parts of the draft, so it was not made.",
    },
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

/** The logical types both ODCS 3.1.0 and 3.2.0 accept, in the order the form offers them. */
export const LOGICAL_TYPES = [
  "string",
  "integer",
  "number",
  "boolean",
  "date",
  "timestamp",
  "time",
  "object",
  "array",
] as const;
export type LogicalType = (typeof LOGICAL_TYPES)[number];

/** Why the server expects a breaking change, as the end of the change hint sentence. */
const BREAKING_REASONS: Record<string, string> = {
  logical_type_changed: "the logical type changed",
  format_changed: "the format changed",
  unit_changed: "the unit changed",
  classification_changed: "the classification changed",
  pii_changed: "the personal data flag changed",
  allowed_values_added: "allowed values were added",
  allowed_values_removed: "allowed values were removed",
};

/**
 * The breaking reasons of a change check as one phrase ("the logical type and the unit changed"
 * reads as "the logical type changed and the unit changed"); null when none is known.
 */
export function breakingReasons(codes: readonly string[]): string | null {
  const phrases = codes.flatMap((code) => {
    const phrase = BREAKING_REASONS[code];
    return phrase === undefined ? [] : [phrase];
  });
  if (phrases.length === 0) return null;
  if (phrases.length === 1) return phrases[0] ?? null;
  return `${phrases.slice(0, -1).join(", ")} and ${phrases.at(-1) ?? ""}`;
}
