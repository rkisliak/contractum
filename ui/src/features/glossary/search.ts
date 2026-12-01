// The typed search params of /glossary/terms and how they map to GET /glossary/terms. Every filter
// lives in the URL, so a filtered view can be bookmarked and shared. A value the URL may not carry
// (an unknown state, a malformed owner) is dropped, never sent to the API.
import type { PrincipalType } from "@/features/admin/principal";
import type { TermListParams } from "./api";
import { CLASSIFICATIONS, type Classification } from "./copy";

/** The API's limit on the search text. */
export const MAX_SEARCH_LENGTH = 200;
/** The API's limit on an owner id. */
const MAX_OWNER_ID_LENGTH = 200;

/** The state filter values besides the default, Approved (absent from the URL). */
export const STATE_FILTERS = [
  "proposed",
  "deprecated",
  "rejected",
  "withdrawn",
  "any",
] as const;
export type StateFilter = (typeof STATE_FILTERS)[number];

export const OWNER_TYPES = ["user", "local_group", "entra_group"] as const;
/** The owner kinds a term can have (a subset of the principal types). */
export type OwnerType = (typeof OWNER_TYPES)[number] & PrincipalType;

export type GlossarySearch = {
  q?: string;
  /** "A" to "Z", or "#" for names that start with anything else. */
  letter?: string;
  state?: StateFilter;
  classification?: Classification;
  /** "yes": PII only; "no": no PII. Words, so the router never turns them into booleans. */
  pii?: "yes" | "no";
  /** A folder id: terms scoped to exactly that folder. */
  folder?: string;
  /** `<type>:<id>`, for example `user:local:3f2a…` or `local_group:9b1c…`. */
  owner?: string;
};

const FOLDER_ID = /^[A-Za-z0-9-]{1,64}$/;

function oneOf<T extends string>(
  values: readonly T[],
  value: unknown,
): T | undefined {
  return typeof value === "string" &&
    (values as readonly string[]).includes(value)
    ? (value as T)
    : undefined;
}

export function parseOwner(
  owner: string | undefined,
): { type: OwnerType; id: string } | null {
  if (owner === undefined) return null;
  const at = owner.indexOf(":");
  if (at < 0) return null;
  const type = oneOf(OWNER_TYPES, owner.slice(0, at));
  const id = owner.slice(at + 1);
  if (type === undefined || id === "" || id.length > MAX_OWNER_ID_LENGTH)
    return null;
  return { type, id };
}

export function ownerParam(type: OwnerType, id: string): string {
  return `${type}:${id}`;
}

/**
 * The route's search validator. Every key is returned, set to undefined when absent or invalid:
 * the router keeps raw keys a validator leaves out.
 */
export function validateGlossarySearch(
  search: Record<string, unknown>,
): GlossarySearch {
  const q =
    typeof search.q === "string"
      ? search.q.trim().slice(0, MAX_SEARCH_LENGTH)
      : "";
  const letter =
    typeof search.letter === "string" ? search.letter.toUpperCase() : "";
  const owner = typeof search.owner === "string" ? search.owner : undefined;
  return {
    q: q || undefined,
    letter: /^[A-Z#]$/.test(letter) ? letter : undefined,
    state: oneOf(STATE_FILTERS, search.state),
    classification: oneOf(CLASSIFICATIONS, search.classification),
    pii: oneOf(["yes", "no"] as const, search.pii),
    folder:
      typeof search.folder === "string" && FOLDER_ID.test(search.folder)
        ? search.folder
        : undefined,
    owner: parseOwner(owner) === null ? undefined : owner,
  };
}

/** Only the set filters, so equal views share one query key (the default state is not sent). */
export function termListParams(search: GlossarySearch): TermListParams {
  const owner = parseOwner(search.owner);
  return {
    ...(search.q ? { q: search.q } : {}),
    ...(search.letter ? { letter: search.letter } : {}),
    ...(search.state ? { state: search.state } : {}),
    ...(search.classification ? { classification: search.classification } : {}),
    ...(search.pii ? { pii: search.pii === "yes" } : {}),
    ...(search.folder ? { folder_id: search.folder } : {}),
    ...(owner ? { owner_type: owner.type, owner_id: owner.id } : {}),
  };
}

/** How many of the five filters (State to Owner) differ from their default: "Filters (2)". */
export function filterCount(search: GlossarySearch): number {
  return [
    search.state,
    search.classification,
    search.pii,
    search.folder,
    search.owner,
  ].filter((value) => value !== undefined).length;
}

/** Any filter, the search text or a letter is set: an empty list means "no match". */
export function isFiltered(search: GlossarySearch): boolean {
  return Boolean(search.q || search.letter) || filterCount(search) > 0;
}

/** The search without unset keys, for navigation (an unset key never reaches the URL). */
export function cleanSearch(search: GlossarySearch): GlossarySearch {
  const { q, letter, state, classification, pii, folder, owner } = search;
  return {
    ...(q ? { q } : {}),
    ...(letter ? { letter } : {}),
    ...(state ? { state } : {}),
    ...(classification ? { classification } : {}),
    ...(pii ? { pii } : {}),
    ...(folder ? { folder } : {}),
    ...(owner ? { owner } : {}),
  };
}

/** A bounded id from the URL, or undefined, so a raw search value never passes through. */
export function boundedId(value: unknown): string | undefined {
  return typeof value === "string" && value !== ""
    ? value.slice(0, 64)
    : undefined;
}
