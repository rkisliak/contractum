// The words of the bound-meaning screens (Phase 22): the folder Glossary tab, the editor's
// opt-out, Where used, the impact preview, meaning chips and glossary updates. Lists say
// "contracts you can see" and never print a count: the server trims every page to the caller.
import type { GlossaryPolicyMode } from "./meaningApi";

export type PolicyChoice = "off" | GlossaryPolicyMode;

const LEVEL_LABELS: Record<PolicyChoice, string> = {
  off: "Off",
  matching: "Matching columns",
  every: "Every column",
};

export const meaningCopy = {
  policy: {
    tab: "Glossary",
    title: "Mandatory glossary binding",
    intro:
      "Ask contract authors in this folder and below to bind columns to glossary terms. A new level warns first and blocks publishing once its grace period ends.",
    loading: "Loading the glossary binding switch",
    notAvailable: "The glossary binding switch of this folder",
    effective: "Applies here",
    own: "Set on this folder",
    ownNone: "Nothing; this folder only inherits",
    inheritedFrom: (folder: string) => `Set at ${folder}`,
    thisFolder: "this folder",
    folderAbove: "a folder above",
    warnsUntil: (day: string) => `Warns until ${day}`,
    enforced: "Enforced",
    none: "Off: matching columns get a suggestion only",
    level: (mode: PolicyChoice) => LEVEL_LABELS[mode],
    levelMeaning: {
      off: "No folder rule. Columns that match a term only get a suggestion.",
      matching: "Columns whose name matches an approved term must be bound.",
      every: "Every column must be bound or marked intentionally not bound.",
    } satisfies Record<PolicyChoice, string>,
    legend: "Level for this folder",
    stricterOnly: (folder: string) =>
      `Set at ${folder}; lower folders can only be stricter`,
    save: "Save level",
    saving: "Saving level…",
    saved: "Glossary binding level saved",
  },
  optOut: {
    action: "Mark intentionally not bound",
    title: "Mark column intentionally not bound",
    intro:
      "The column gets a glossaryBinding custom property, so the binding rules stop asking for a term. Reviewers see the reason.",
    reason: "Reason",
    reasonHelper: "Say why no glossary term fits this column.",
    reasonRequired: "Enter a reason.",
    cancel: "Cancel",
    confirm: "Mark not bound",
    done: "Column marked intentionally not bound. Save the draft to keep it.",
    refused:
      "The editor could not add the marker safely here. Add a glossaryBinding custom property to the column by hand.",
    stale: "Validate again to mark this column from the current text.",
  },
  usage: {
    tab: "Where used",
    caption: "Contracts that bind this term",
    loading: "Loading where the term is used",
    contract: "Contract",
    version: "Version",
    columns: "Bound columns",
    olderVersions: "Older versions",
    moreVersions: "and more versions",
    emptyHeading: "No contract you can see uses this term",
    emptyBody:
      "Published contracts that bind the term show here once you can read them.",
    loadMore: "Load more contracts",
    loadingMore: "Loading more contracts…",
    column: (name: string | null, major: number) =>
      `${name ?? "unnamed column"} (v${String(major)})`,
  },
  impact: {
    heading: "Contracts you can see that this affects",
    loading: "Checking affected contracts",
    bound: "Bound to the current version",
    boundHelp:
      "These columns use the major version this breaking change replaces.",
    newMatches: "Would newly match",
    newMatchesHelp: "Unbound columns whose names equal a new name or synonym.",
    empty: "No contract you can see is affected",
    showMore: "Show more",
    showingMore: "Checking more contracts…",
    columns: (names: string[]) => names.join(", "),
  },
  chips: {
    label: (name: string, version: string) => `${name} v${version}`,
    unavailable: "Meaning not available",
    heading: "Meaning",
    state: (state: string) =>
      ({
        approved: "Approved",
        superseded: "Superseded",
        deprecated: "Deprecated",
        proposed: "Proposed",
      })[state] ?? state,
  },
  updates: {
    title: "Glossary updates",
    intro:
      "Bound terms that moved to a newer major version or were deprecated. Review the columns and bind the current version.",
    newerMajor: (name: string, pinned: number, current: number) =>
      `${name}: bound to v${String(pinned)}, now v${String(current)}`,
    deprecated: (name: string, pinned: number) =>
      `${name}: bound to v${String(pinned)}, deprecated`,
    unnamed: "A term you cannot see",
    homeEmpty: "No bound term moved on in the contracts you can edit.",
    loading: "Loading glossary updates",
    loadMore: "Load more",
    loadingMore: "Loading more…",
  },
};
