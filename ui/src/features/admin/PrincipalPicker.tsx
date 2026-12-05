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
function candidatesQuery(
  api: ReturnType<typeof useApi>,
  type: PrincipalType,
  folderId: string | undefined,
  enabled: boolean,
) {
  return {
    queryKey: ["identity", "picker", type, folderId ?? null],
    enabled,
    queryFn: async (): Promise<CandidateList> => {
      switch (type) {
        case "user": {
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
                type,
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
                type,
                id: u.principal_id,
                label: u.display_name,
                hint: `${u.preferred_username ?? u.object_id} · Entra`,
                disabled: !u.is_active,
                terms: terms(
                  u.display_name,
                  u.preferred_username,
                  u.object_id,
                  u.id,
                ),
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
        case "local_group": {
          if (folderId) {
            const { data } = await api.GET(
              "/api/v1/identity/folders/{folder_id}/grantable-groups",
              { params: { path: { folder_id: folderId } } },
            );
            return {
              items: (data?.items ?? []).map((g) => ({
                type,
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
              type,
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
        case "entra_group": {
          const all = await fetchAllPages(async (query) => {
            const { data } = await api.GET("/api/v1/identity/entra/groups", {
              params: { query },
            });
            return data;
          });
          return {
            items: all.items.map((g) => ({
              type,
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
        case "service_account": {
          const all = await fetchAllPages(async (query) => {
            const { data } = await api.GET(
              "/api/v1/identity/service-accounts",
              { params: { query } },
            );
            return data;
          });
          return {
            items: all.items.map((a) => ({
              type,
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
        case "service_principal": {
          const all = await fetchAllPages(async (query) => {
            const { data } = await api.GET(
              "/api/v1/identity/entra/service-principals",
              { params: { query } },
            );
            return data;
          });
          return {
            items: all.items.map((sp) => ({
              type,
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
      }
    },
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
  const [search, setSearch] = useState(compact ? (value?.label ?? "") : "");
  // The compact picker's text follows a value set from outside (a URL, Clear filters); typing
  // changes the text first, so a value cleared by typing keeps what was typed.
  const [syncedLabel, setSyncedLabel] = useState(value?.label ?? null);
  const valueLabel = value?.label ?? null;
  if (compact && valueLabel !== syncedLabel) {
    setSyncedLabel(valueLabel);
    if (valueLabel !== null) setSearch(valueLabel);
    else if (search === syncedLabel) setSearch("");
  }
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
  // "users", "local groups", "Entra groups": Entra stays a proper noun.
  const typeName = compact ? compact.label : PRINCIPAL_TYPE_LABELS[type];
  const typeLabel = typeName.startsWith("Entra")
    ? typeName.charAt(0) + typeName.slice(1).toLowerCase()
    : typeName.toLowerCase();
  const keyOf = (c: Candidate) => (compact ? `${c.type}|${c.id}` : c.id);
  const offerUsername =
    !compact &&
    allowUsername &&
    type === "user" &&
    me.data !== undefined &&
    !canList &&
    searching &&
    USERNAME_LIKE.test(typed);
  // A pasted full object ID finds exactly that item; anything else matches as a substring.
  const matches = !searching
    ? []
    : (candidates.data?.items ?? []).filter((c) =>
        GUID.test(needle)
          ? c.terms.includes(needle)
          : c.terms.some((term) => term.includes(needle)),
      );
  const shown = matches.slice(0, SHOWN_MAX);

  const pickedCandidate = value
    ? (candidates.data?.items ?? []).find(
        (c) => c.id === value.id && c.type === value.type,
      )
    : undefined;
  const pickedHint =
    value === null
      ? undefined
      : value.username !== undefined
        ? USERNAME_NOTE
        : pickedCandidate?.hint;
  const options: ComboboxOption[] = [
    ...(offerUsername
      ? [
          {
            key: USERNAME_KEY,
            label: `Use local username “${typed}”`,
            detail: USERNAME_NOTE,
          },
        ]
      : []),
    ...shown.map((c) => ({
      key: keyOf(c),
      label: c.disabled ? `${c.label} (deactivated)` : c.label,
      // Several types share the compact list: an Entra group's hint is its object ID alone.
      detail:
        compact && c.type === "entra_group"
          ? `${PRINCIPAL_TYPE_LABELS.entra_group} · ${c.hint}`
          : c.hint,
      disabled: c.disabled,
    })),
  ];
  const loaded = canList && candidates.isSuccess;
  let status: ComboboxStatus | null = null;
  if (searching && canList && candidates.isPending)
    status = { text: `Loading ${typeLabel}s…`, busy: true };
  else if (searching && (loaded || offerUsername)) {
    if (options.length === 0) status = { text: `No ${typeLabel}s match.` };
    else if (matches.length > shown.length)
      status = {
        text: `Showing ${String(shown.length)} of ${String(matches.length)} matches. ${NARROW}.`,
      };
  }
  // The compact picker has no lines under the field: its hint and notices are the status line.
  if (compact && status === null) {
    if (!searching) status = { text: HINT };
    else if (!canList) status = { text: unavailable(typeLabel) };
    else if (candidates.isError)
      status = { text: `The ${typeLabel} list could not be loaded.` };
    else if (candidates.data?.partial)
      status = { text: "Some directories could not be listed." };
    else if (candidates.data?.truncated)
      status = { text: truncatedNote(typeLabel) };
  }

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
        status={status}
        error={error}
        onValueChange={(next) => {
          setSearch(next);
          if (value) onChange(null);
        }}
        onSelect={(option) => {
          const c = shown.find((item) => keyOf(item) === option.key);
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
        helper={value ? pickedHint : HINT}
        options={options}
        selectedKey={
          value === null
            ? null
            : value.username !== undefined
              ? USERNAME_KEY
              : value.id
        }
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
      {searching && !canList && !offerUsername ? (
        <p className={styles.muted}>{unavailable(typeLabel)}</p>
      ) : null}
      {searching && canList && candidates.isError ? (
        <Alert intent="warning">
          The {typeLabel} list could not be loaded.
        </Alert>
      ) : null}
      {searching && canList && candidates.data?.partial ? (
        <p className={styles.muted}>Some directories could not be listed.</p>
      ) : null}
      {searching && canList && candidates.data?.truncated ? (
        <p className={styles.muted}>{truncatedNote(typeLabel)}</p>
      ) : null}
      {error ? (
        <p role="alert" className={styles.error}>
          {error}
        </p>
      ) : null}
    </fieldset>
  );
}
