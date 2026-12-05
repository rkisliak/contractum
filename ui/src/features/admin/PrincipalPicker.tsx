// The shared principal picker (D-UI-12-08, quick 261119-l30, 261119-r5g): a type select and a
// searchable dropdown (Combobox) over the matching list endpoints. It is search-only: until two characters are typed it
// shows a hint and requests nothing, then it matches display name, username, email, object ID and
// record id, shows at most 20 matches and asks the user to type more to narrow the rest. A pasted
// full object ID finds exactly that item. It shows display names and builds `principal_id` in the
// documented shape, so nobody types `local:<uuid>`. Deactivated principals are listed but disabled.
// Listing users needs the root-level `user:read`: without it the user lists are never requested; where
// the API accepts it (`allowUsername`: grants, group members) an Org admin can still name a local
// user by exact username through the "Use local username" result. There are no free-text fields:
// an unregistered Entra group is registered first, on Groups > New > Register Entra group.
import { useQueries } from "@tanstack/react-query";
import { useId, useState } from "react";
import { Alert } from "@/components/Alert";
import {
  Combobox,
  type ComboboxOption,
  type ComboboxStatus,
} from "@/components/Combobox";
import { SelectField } from "@/components/form";
import { hasGlobal, useMe } from "@/features/access/useMe";
import { cx } from "@/lib/cx";
import { fetchAllPages, MAX_PAGES, PAGE_LIMIT } from "@/lib/fetchAllPages";
import {
  PRINCIPAL_TYPE_LABELS,
  principalIdOf,
  type PrincipalType,
} from "./principal";
import { useApi } from "./shared";
import styles from "./admin.module.css";

export type PickedPrincipal = {
  type: PrincipalType;
  /** Empty when the principal is a local user named by `username`. */
  id: string;
  label: string;
  /** A local user named by exact username; the server resolves it (unknown-principal if not). */
  username?: string;
};

type Candidate = PickedPrincipal & {
  hint: string;
  disabled: boolean;
  /** Lower-cased texts the search matches: names, username, email, object ID and record id. */
  terms: string[];
};

const terms = (...values: (string | null | undefined)[]): string[] =>
  values.flatMap((value) =>
    value === null || value === undefined || value === ""
      ? []
      : [value.toLowerCase()],
  );

/** Fewer characters than this request nothing: the lists have no server search. */
const MIN_CHARS = 2;
const HINT = "Type at least 2 characters: name, username, email or object ID";
const NARROW = "Type more to narrow the list";
const USERNAME_KEY = "__local-username__";
const USERNAME_NOTE = "The server checks that this username exists";

/** What a typed local username may look like (the server decides whether it exists). */
const USERNAME_LIKE = /^[A-Za-z0-9._@-]+$/;

const GUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

const unavailable = (typeLabel: string) =>
  `The list of ${typeLabel}s is not available at your access level.`;
const truncatedNote = (typeLabel: string) =>
  `Only the first ${String(MAX_PAGES * PAGE_LIMIT)} ${typeLabel}s could be loaded.`;

/** At most this many matches are rendered; the search narrows the rest. */
const SHOWN_MAX = 20;

type CandidateList = {
  items: Candidate[];
  /** A directory could not be listed (the other one could). */
  partial: boolean;
  /** A list was longer than the page cap; only the first records are offered. */
  truncated: boolean;
};

// The list endpoints have no server search, so each list is read to its end (fetchAllPages) and
// filtered here; a record past the first page is found like any other.
type Api = ReturnType<typeof useApi>;

async function userCandidates(api: Api): Promise<CandidateList> {
  const [local, entra] = await Promise.allSettled([
    fetchAllPages(async (query) => {
      const { data } = await api.GET("/api/v1/identity/users", {
        params: { query },
      });
      return data;
    }),
    fetchAllPages(async (query) => {
      const { data } = await api.GET("/api/v1/identity/entra/users", {
        params: { query },
      });
      return data;
    }),
  ]);
  const items: Candidate[] = [];
  let truncated = false;
  if (local.status === "fulfilled") {
    truncated ||= local.value.truncated;
    for (const u of local.value.items)
      items.push({
        type: "user",
        id: principalIdOf.localUser(u.id),
        label: u.display_name,
        hint: `${u.username} · Local`,
        disabled: !u.is_active,
        terms: terms(u.display_name, u.username, u.email, u.id),
      });
  }
  if (entra.status === "fulfilled") {
    truncated ||= entra.value.truncated;
    for (const u of entra.value.items)
      items.push({
        type: "user",
        id: u.principal_id,
        label: u.display_name,
        hint: `${u.preferred_username ?? u.object_id} · Entra`,
        disabled: !u.is_active,
        terms: terms(u.display_name, u.preferred_username, u.object_id, u.id),
      });
  }
  if (local.status === "rejected" && entra.status === "rejected")
    throw local.reason;
  return {
    items,
    partial: local.status === "rejected" || entra.status === "rejected",
    truncated,
  };
}

async function localGroupCandidates(
  api: Api,
  folderId: string | undefined,
): Promise<CandidateList> {
  if (folderId) {
    const { data } = await api.GET(
      "/api/v1/identity/folders/{folder_id}/grantable-groups",
      { params: { path: { folder_id: folderId } } },
    );
    return {
      items: (data?.items ?? []).map((g) => ({
        type: "local_group",
        id: principalIdOf.localGroup(g.id),
        label: g.name,
        hint: "Local group",
        disabled: false,
        terms: terms(g.name, g.id),
      })),
      partial: false,
      truncated: false,
    };
  }
  const all = await fetchAllPages(async (query) => {
    const { data } = await api.GET("/api/v1/identity/groups", {
      params: { query },
    });
    return data;
  });
  return {
    items: all.items.map((g) => ({
      type: "local_group",
      id: principalIdOf.localGroup(g.id),
      label: g.name,
      hint: "Local group",
      disabled: false,
      terms: terms(g.name, g.id),
    })),
    partial: false,
    truncated: all.truncated,
  };
}

async function entraGroupCandidates(api: Api): Promise<CandidateList> {
  const all = await fetchAllPages(async (query) => {
    const { data } = await api.GET("/api/v1/identity/entra/groups", {
      params: { query },
    });
    return data;
  });
  return {
    items: all.items.map((g) => ({
      type: "entra_group",
      id: principalIdOf.entraGroup(g.object_id),
      label: g.display_name,
      hint: g.object_id,
      disabled: false,
      terms: terms(g.display_name, g.object_id, g.id),
    })),
    partial: false,
    truncated: all.truncated,
  };
}

async function serviceAccountCandidates(api: Api): Promise<CandidateList> {
  const all = await fetchAllPages(async (query) => {
    const { data } = await api.GET("/api/v1/identity/service-accounts", {
      params: { query },
    });
    return data;
  });
  return {
    items: all.items.map((a) => ({
      type: "service_account",
      id: a.principal_id,
      label: a.name,
      hint: "Service account",
      disabled: !a.is_active,
      terms: terms(a.name, a.id),
    })),
    partial: false,
    truncated: all.truncated,
  };
}

async function servicePrincipalCandidates(api: Api): Promise<CandidateList> {
  const all = await fetchAllPages(async (query) => {
    const { data } = await api.GET(
      "/api/v1/identity/entra/service-principals",
      { params: { query } },
    );
    return data;
  });
  return {
    items: all.items.map((sp) => ({
      type: "service_principal",
      id: sp.principal_id,
      label: sp.display_name,
      hint: sp.object_id,
      disabled: !sp.is_active,
      terms: terms(sp.display_name, sp.object_id, sp.id),
    })),
    partial: false,
    truncated: all.truncated,
  };
}

const CANDIDATE_LOADERS: Record<
  PrincipalType,
  (api: Api, folderId: string | undefined) => Promise<CandidateList>
> = {
  user: userCandidates,
  local_group: localGroupCandidates,
  entra_group: entraGroupCandidates,
  service_account: serviceAccountCandidates,
  service_principal: servicePrincipalCandidates,
};

function candidatesQuery(
  api: Api,
  type: PrincipalType,
  folderId: string | undefined,
  enabled: boolean,
) {
  return {
    queryKey: ["identity", "picker", type, folderId ?? null],
    enabled,
    queryFn: () => CANDIDATE_LOADERS[type](api, folderId),
  };
}

type MergedCandidates = {
  data: CandidateList | undefined;
  isPending: boolean;
  isError: boolean;
  isSuccess: boolean;
};

/** One answer over the lists of one or more principal types (the compact picker reads several). */
function mergeCandidates(
  results: {
    data?: CandidateList;
    isPending: boolean;
    isError: boolean;
    isSuccess: boolean;
  }[],
): MergedCandidates {
  const loaded = results.flatMap((result) =>
    result.data ? [result.data] : [],
  );
  return {
    data:
      loaded.length === 0
        ? undefined
        : {
            items: loaded.flatMap((list) => list.items),
            partial:
              loaded.some((list) => list.partial) ||
              results.some((result) => result.isError),
            truncated: loaded.some((list) => list.truncated),
          },
    isPending: results.some((result) => result.isPending),
    isError: results.length > 0 && results.every((result) => result.isError),
    isSuccess: results.some((result) => result.isSuccess),
  };
}

/**
 * The compact form for a filter row: one combobox under `label` that searches every type in
 * `types` at once (no fieldset, no type select, no helper line; hints and notices are the popup's
 * status line), with `placeholder` for "no one chosen". The text follows `value`'s label, so a
 * filter restored from the URL shows its principal.
 */
export type CompactPicker = {
  label: string;
  placeholder?: string;
  /** A helper line under the field (the term form's Owner); filters leave it out. */
  helper?: string;
};

/** "users", "local groups", "Entra groups": Entra stays a proper noun. */
function typeLabelOf(name: string): string {
  return name.startsWith("Entra")
    ? name.charAt(0) + name.slice(1).toLowerCase()
    : name.toLowerCase();
}

// The compact picker's text follows a value set from outside (a URL, Clear filters); typing
// changes the text first, so a value cleared by typing keeps what was typed.
function useSearchText(
  compact: boolean,
  value: PickedPrincipal | null,
): [string, (next: string) => void] {
  const [search, setSearch] = useState(compact ? (value?.label ?? "") : "");
  const [syncedLabel, setSyncedLabel] = useState(value?.label ?? null);
  const valueLabel = value?.label ?? null;
  if (compact && valueLabel !== syncedLabel) {
    setSyncedLabel(valueLabel);
    if (valueLabel !== null) setSearch(valueLabel);
    else if (search === syncedLabel) setSearch("");
  }
  return [search, setSearch];
}

// A pasted full object ID finds exactly that item; anything else matches as a substring.
function matching(items: Candidate[], needle: string): Candidate[] {
  if (GUID.test(needle)) return items.filter((c) => c.terms.includes(needle));
  return items.filter((c) => c.terms.some((term) => term.includes(needle)));
}

function hintOf(
  value: PickedPrincipal | null,
  items: Candidate[],
): string | undefined {
  if (value === null) return undefined;
  if (value.username !== undefined) return USERNAME_NOTE;
  return items.find((c) => c.id === value.id && c.type === value.type)?.hint;
}

const keyOf = (c: Candidate, compact: boolean) =>
  compact ? `${c.type}|${c.id}` : c.id;

function selectedKeyOf(value: PickedPrincipal | null): string | null {
  if (value === null) return null;
  return value.username === undefined ? value.id : USERNAME_KEY;
}

function optionOf(c: Candidate, compact: boolean): ComboboxOption {
  return {
    key: keyOf(c, compact),
    label: c.disabled ? `${c.label} (deactivated)` : c.label,
    // Several types share the compact list: an Entra group's hint is its object ID alone.
    detail:
      compact && c.type === "entra_group"
        ? `${PRINCIPAL_TYPE_LABELS.entra_group} · ${c.hint}`
        : c.hint,
    disabled: c.disabled,
  };
}

type SearchState = {
  searching: boolean;
  canList: boolean;
  offerUsername: boolean;
  candidates: MergedCandidates;
  typeLabel: string;
};

/** The popup's status line while a search runs: loading, nothing found or too many. */
function resultStatus(
  { searching, canList, offerUsername, candidates, typeLabel }: SearchState,
  options: number,
  shown: number,
  matches: number,
): ComboboxStatus | null {
  if (!searching) return null;
  if (canList && candidates.isPending)
    return { text: `Loading ${typeLabel}s…`, busy: true };
  const loaded = canList && candidates.isSuccess;
  if (!loaded && !offerUsername) return null;
  if (options === 0) return { text: `No ${typeLabel}s match.` };
  if (matches <= shown) return null;
  return {
    text: `Showing ${String(shown)} of ${String(matches)} matches. ${NARROW}.`,
  };
}

// The compact picker has no lines under the field: its hint and notices are the status line.
function compactStatus({
  searching,
  canList,
  candidates,
  typeLabel,
}: SearchState): ComboboxStatus | null {
  if (!searching) return { text: HINT };
  if (!canList) return { text: unavailable(typeLabel) };
  if (candidates.isError)
    return { text: `The ${typeLabel} list could not be loaded.` };
  if (candidates.data?.partial)
    return { text: "Some directories could not be listed." };
  if (candidates.data?.truncated) return { text: truncatedNote(typeLabel) };
  return null;
}

/** The lines under the full picker's search box. */
function SearchNotices({
  searching,
  canList,
  offerUsername,
  candidates,
  typeLabel,
}: Readonly<SearchState>) {
  if (!searching) return null;
  if (!canList) {
    return offerUsername ? null : (
      <p className={styles.muted}>{unavailable(typeLabel)}</p>
    );
  }
  return (
    <>
      {candidates.isError ? (
        <Alert intent="warning">
          The {typeLabel} list could not be loaded.
        </Alert>
      ) : null}
      {candidates.data?.partial ? (
        <p className={styles.muted}>Some directories could not be listed.</p>
      ) : null}
      {candidates.data?.truncated ? (
        <p className={styles.muted}>{truncatedNote(typeLabel)}</p>
      ) : null}
    </>
  );
}

export function PrincipalPicker({
  types,
  folderId,
  value,
  onChange,
  error,
  allowUsername = false,
  compact,
}: Readonly<{
  types: PrincipalType[];
  /** Granting at a folder: local groups come from that folder's grantable groups. */
  folderId?: string;
  value: PickedPrincipal | null;
  onChange: (value: PickedPrincipal | null) => void;
  error?: string;
  /** Offer "Use local username" for a caller who cannot list users (the API accepts `username`). */
  allowUsername?: boolean;
  compact?: CompactPicker;
}>) {
  const ids = useId();
  const me = useMe();
  const api = useApi();
  const [type, setType] = useState<PrincipalType>(types[0] ?? "user");
  const [search, setSearch] = useSearchText(compact !== undefined, value);
  const typed = search.trim();
  const needle = typed.toLowerCase();
  // Both user lists need the root-level user:read: without it they are never requested.
  const listable = (t: PrincipalType) =>
    t !== "user" || (me.data !== undefined && hasGlobal(me.data, "user:read"));
  const loadTypes = compact ? types.filter(listable) : [type];
  const canList = compact ? loadTypes.length > 0 : listable(type);
  const searching = needle.length >= MIN_CHARS;
  const candidates = mergeCandidates(
    useQueries({
      queries: loadTypes.map((t) =>
        candidatesQuery(api, t, folderId, searching && listable(t)),
      ),
    }),
  );
  const typeName = compact ? compact.label : PRINCIPAL_TYPE_LABELS[type];
  const typeLabel = typeLabelOf(typeName);
  const isCompact = compact !== undefined;
  const offerUsername =
    !compact &&
    allowUsername &&
    type === "user" &&
    me.data !== undefined &&
    !canList &&
    searching &&
    USERNAME_LIKE.test(typed);
  const items = candidates.data?.items ?? [];
  const matches = searching ? matching(items, needle) : [];
  const shown = matches.slice(0, SHOWN_MAX);
  const options: ComboboxOption[] = shown.map((c) => optionOf(c, isCompact));
  if (offerUsername) {
    options.unshift({
      key: USERNAME_KEY,
      label: `Use local username “${typed}”`,
      detail: USERNAME_NOTE,
    });
  }
  const state: SearchState = {
    searching,
    canList,
    offerUsername,
    candidates,
    typeLabel,
  };
  const status = resultStatus(
    state,
    options.length,
    shown.length,
    matches.length,
  );

  if (compact)
    return (
      <Combobox
        id={`${ids}-search`}
        label={compact.label}
        listLabel={`${compact.label} results`}
        controlSize="small"
        value={search}
        placeholder={compact.placeholder}
        helper={compact.helper}
        options={options}
        selectedKey={value === null ? null : `${value.type}|${value.id}`}
        status={status ?? compactStatus(state)}
        error={error}
        onValueChange={(next) => {
          setSearch(next);
          if (value) onChange(null);
        }}
        onSelect={(option) => {
          const c = shown.find((item) => keyOf(item, true) === option.key);
          if (!c) return;
          setSearch(c.label);
          onChange({ type: c.type, id: c.id, label: c.label });
        }}
      />
    );

  return (
    <fieldset className={cx(styles.form, styles.fieldset)}>
      <legend className={styles.sectionHeading}>Principal</legend>
      {types.length > 1 ? (
        <SelectField
          id={`${ids}-type`}
          label="Principal type"
          value={type}
          options={types.map((t) => ({
            value: t,
            label: PRINCIPAL_TYPE_LABELS[t],
          }))}
          onChange={(event) => {
            setType(event.target.value as PrincipalType);
            setSearch("");
            onChange(null);
          }}
        />
      ) : null}
      <Combobox
        id={`${ids}-search`}
        label={`Search ${typeLabel}s`}
        listLabel={`${PRINCIPAL_TYPE_LABELS[type]} results`}
        controlSize="small"
        value={search}
        helper={value ? hintOf(value, items) : HINT}
        options={options}
        selectedKey={selectedKeyOf(value)}
        status={status}
        onValueChange={(next) => {
          setSearch(next);
          if (value) onChange(null);
        }}
        onSelect={(option) => {
          if (option.key === USERNAME_KEY) {
            setSearch(typed);
            onChange({ type, id: "", label: typed, username: typed });
            return;
          }
          const c = shown.find((item) => item.id === option.key);
          if (!c) return;
          setSearch(c.label);
          onChange({ type: c.type, id: c.id, label: c.label });
        }}
      />
      <SearchNotices {...state} />
      {error ? (
        <p role="alert" className={styles.error}>
          {error}
        </p>
      ) : null}
    </fieldset>
  );
}
