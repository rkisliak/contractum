// /glossary/abbreviations: the short forms search and matching expand, for example cust to
// customer. Everyone who sees the glossary reads the built-in list and the list of the selected
// Organization; the "Organization" select appears only when the caller sees more than one
// Organization (with one, the description names it). "Search abbreviations" filters by `?q=`
// (300 ms debounce). Columns: Abbreviation (monospace row header), Stands for, Source ("Built-in"
// or the Organization), Added by (Organization rows only) and, for callers who curate the glossary
// at the selected Organization, "Remove abbreviation {abbr}" on that Organization's rows. Built-in
// rows are read-only. "Add abbreviation" is the tab's header action for the same callers. The API
// decides every change again.
import { Building2, Plus, SearchX, Trash2 } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import type { Folder, GlossaryAbbreviation } from "@/api/types";
import { Badge } from "@/components/Badge";
import { Button, IconButton } from "@/components/Button";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { DataTable, type Column } from "@/components/DataTable";
import { SelectField, TextField } from "@/components/form";
import { PrincipalName } from "@/components/PrincipalName";
import { ProblemAlert } from "@/components/ProblemAlert";
import { EmptyState, Skeleton } from "@/components/states";
import { useCapabilities } from "@/features/access/useCapabilities";
import { useHeldAccess } from "@/features/access/useHeldAccess";
import { useFolderList } from "@/features/folders/api";
import { cx } from "@/lib/cx";
import { problemOf } from "@/lib/unexpected";
import { AddAbbreviationDialog } from "./AddAbbreviationDialog";
import { useAbbreviations, useRemoveAbbreviation } from "./api";
import { glossaryCopy } from "./copy";
import { GlossaryListHeader } from "./GlossaryPage";
import { CURATE } from "./ImportDialog";
import { boundedId } from "./search";
import { foldersHolding } from "./TermForm";
import styles from "./glossary.module.css";
import pageStyles from "./GlossaryPage.module.css";

const copy = glossaryCopy.abbreviations;

/** The API's limit on the search text. */
export const MAX_ABBREVIATION_SEARCH = 64;
const SEARCH_DEBOUNCE_MS = 300;

export type AbbreviationSearch = {
  /** The selected Organization's folder id. */
  org?: string;
  q?: string;
};

/** `?org=&q=`: an absent or invalid value is undefined; the search text is trimmed and cut. */
export function validateAbbreviationSearch(
  raw: Record<string, unknown>,
): AbbreviationSearch {
  const q =
    typeof raw.q === "string"
      ? raw.q.trim().slice(0, MAX_ABBREVIATION_SEARCH)
      : "";
  return { org: boundedId(raw.org), q: q === "" ? undefined : q };
}

/**
 * The Organization to show: the one in the URL when the caller sees it, else the first one the
 * caller curates, else the first one by name; null when the caller sees no Organization.
 */
export function selectedOrganization(
  organizations: readonly Folder[],
  curatable: ReadonlySet<string>,
  requested: string | undefined,
): Folder | null {
  return (
    organizations.find((org) => org.id === requested) ??
    organizations.find((org) => curatable.has(org.id)) ??
    organizations[0] ??
    null
  );
}

/** "Built-in", or the Organization's name with its icon. */
function SourceBadge({
  row,
  organization,
}: {
  row: GlossaryAbbreviation;
  organization: string;
}) {
  return row.source === "builtin" ? (
    <Badge intent="neutral">{copy.builtIn}</Badge>
  ) : (
    <Badge intent="neutral" icon={Building2}>
      {organization}
    </Badge>
  );
}

function abbreviationColumns({
  orgName,
  curatedOrgId,
  onRemove,
}: {
  orgName: (id: string | null) => string;
  /** The Organization whose rows the caller may remove; null for a reader. */
  curatedOrgId: string | null;
  onRemove: (row: GlossaryAbbreviation) => void;
}): Column<GlossaryAbbreviation>[] {
  return [
    {
      id: "abbr",
      header: copy.abbreviation,
      rowHeader: true,
      // Below 768px the word and the source follow under the abbreviation, so the row keeps its
      // width for the text and the remove action stays on screen.
      cell: (row) => (
        <div className={styles.termCell}>
          <span className={styles.abbr}>{row.abbr}</span>
          <span className={cx(styles.phoneDetails, styles.badgeBox)}>
            <span className={styles.phoneWord}>{row.expansion}</span>
            <SourceBadge
              row={row}
              organization={orgName(row.organization_id)}
            />
          </span>
        </div>
      ),
    },
    {
      id: "expansion",
      header: copy.standsFor,
      hideBelow: 768,
      cell: (row) => row.expansion,
    },
    {
      id: "source",
      header: copy.source,
      hideBelow: 768,
      cell: (row) => (
        <SourceBadge row={row} organization={orgName(row.organization_id)} />
      ),
    },
    {
      id: "addedBy",
      header: copy.addedBy,
      hideBelow: 768,
      cell: (row) =>
        row.source === "builtin" ? null : <PrincipalName id={row.added_by} />,
    },
    ...(curatedOrgId !== null
      ? [
          {
            id: "actions",
            header: copy.actions,
            align: "end" as const,
            nowrap: true,
            cell: (row: GlossaryAbbreviation) =>
              row.source === "organization" &&
              row.organization_id === curatedOrgId ? (
                <IconButton
                  icon={Trash2}
                  aria-label={copy.removeFor(row.abbr)}
                  variant="ghost"
                  size={32}
                  onClick={() => {
                    onRemove(row);
                  }}
                />
              ) : null,
          },
        ]
      : []),
  ];
}

/** The failed, loading or empty state of the list, else its table. */
function AbbreviationList({
  folders,
  held,
  list,
  ready,
  columns,
  searched,
  onClearSearch,
}: Readonly<{
  folders: ReturnType<typeof useFolderList>;
  held: ReturnType<typeof useHeldAccess>;
  list: ReturnType<typeof useAbbreviations>;
  ready: boolean;
  columns: Column<GlossaryAbbreviation>[];
  searched: boolean;
  onClearSearch: () => void;
}>) {
  if (folders.error || held.error)
    return (
      <ProblemAlert
        problem={problemOf(folders.error ?? held.error)}
        onRetry={() => {
          void folders.refetch();
          held.refetch();
        }}
      />
    );
  if (list.error)
    return (
      <ProblemAlert problem={problemOf(list.error)} onRetry={list.refetch} />
    );
  if (!ready || list.isPending)
    return <Skeleton label={copy.loading} rows={6} />;
  if (list.rows.length === 0)
    return (
      <EmptyState
        icon={SearchX}
        heading={copy.emptyHeading}
        body={copy.emptyBody}
        action={
          searched ? (
            <Button variant="secondary" size="small" onClick={onClearSearch}>
              {copy.clearSearch}
            </Button>
          ) : undefined
        }
      />
    );
  return (
    <DataTable
      caption={copy.caption}
      captionHidden
      columns={columns}
      rows={list.rows}
      getRowId={(row) => row.id ?? `builtin:${row.abbr}`}
      loadMore={{
        hasMore: list.hasMore,
        isLoadingMore: list.isLoadingMore,
        onLoadMore: list.loadMore,
        error: list.pageError,
        label: copy.loadMore,
        busyLabel: copy.loadingMore,
      }}
    />
  );
}

export function AbbreviationsPage({
  search,
  onSearchChange,
}: Readonly<{
  search: AbbreviationSearch;
  onSearchChange: (next: AbbreviationSearch) => void;
}>) {
  const ids = useId();
  const folders = useFolderList();
  const held = useHeldAccess();
  const all = folders.data?.folders ?? [];
  const organizations = all
    .filter((folder) => folder.kind === "organization")
    .sort((a, b) => a.display_name.localeCompare(b.display_name));
  const curatable = new Set(
    held.data === undefined
      ? []
      : foldersHolding(all, held.data, CURATE).map((folder) => folder.id),
  );
  const ready = folders.data !== undefined && held.data !== undefined;
  const selected = ready
    ? selectedOrganization(organizations, curatable, search.org)
    : null;
  const capabilities = useCapabilities(selected?.id, {
    enabled: selected !== null,
  });
  const canCurate = selected !== null && capabilities.can(CURATE);

  const q = search.q ?? "";
  const list = useAbbreviations(selected?.id ?? null, q, ready);
  const remove = useRemoveAbbreviation(selected?.id ?? "");
  const [removing, setRemoving] = useState<GlossaryAbbreviation | null>(null);
  const [adding, setAdding] = useState(false);

  // The search box applies 300 ms after the last key, or at once on Enter.
  const [draft, setDraft] = useState(q);
  const timer = useRef<number | undefined>(undefined);
  useEffect(
    () => () => {
      window.clearTimeout(timer.current);
    },
    [],
  );
  const currentSearch = useRef(search);
  useEffect(() => {
    currentSearch.current = search;
  });
  function update(next: Partial<AbbreviationSearch>) {
    window.clearTimeout(timer.current);
    onSearchChange({ ...currentSearch.current, ...next });
  }
  function applySearch(value: string) {
    update({ q: value.trim() || undefined });
  }

  // An Organization the caller reads terms of but cannot see in the folder list (a Team member
  // sees the Organization's list, not its folder) reads as "Organization".
  const orgName = (id: string | null) =>
    organizations.find((org) => org.id === id)?.display_name ??
    copy.unknownOrganization;

  const columns = abbreviationColumns({
    orgName,
    curatedOrgId: canCurate ? selected.id : null,
    onRemove: setRemoving,
  });

  const description =
    organizations.length === 1 && selected !== null
      ? `${copy.description} ${copy.oneOrganization(selected.display_name)}`
      : copy.description;

  return (
    <>
      <GlossaryListHeader
        documentTitle={glossaryCopy.tabs.abbreviations}
        description={description}
        // The tab's own action replaces Propose term and Import terms; readers get none.
        actions={
          canCurate ? (
            <Button
              variant="primary"
              size="small"
              icon={Plus}
              onClick={() => {
                setAdding(true);
              }}
            >
              {copy.add}
            </Button>
          ) : null
        }
      />
      <div className={pageStyles.stack}>
        <form
          role="search"
          aria-label={copy.toolbarLabel}
          className={styles.abbreviationToolbar}
          onSubmit={(event) => {
            event.preventDefault();
            applySearch(draft);
          }}
        >
          {organizations.length > 1 && selected !== null ? (
            <div className={styles.abbreviationOrg}>
              <SelectField
                id={`${ids}-org`}
                label={copy.organization}
                controlSize="small"
                value={selected.id}
                options={organizations.map((org) => ({
                  value: org.id,
                  label: org.display_name,
                }))}
                onChange={(event) => {
                  update({ org: event.target.value });
                }}
              />
            </div>
          ) : null}
          <div className={styles.abbreviationSearch}>
            <TextField
              id={`${ids}-search`}
              label={copy.search}
              type="search"
              autoComplete="off"
              controlSize="small"
              maxLength={MAX_ABBREVIATION_SEARCH}
              value={draft}
              onChange={(event) => {
                const value = event.target.value;
                setDraft(value);
                window.clearTimeout(timer.current);
                timer.current = window.setTimeout(() => {
                  applySearch(value);
                }, SEARCH_DEBOUNCE_MS);
              }}
            />
          </div>
        </form>
        <AbbreviationList
          folders={folders}
          held={held}
          list={list}
          ready={ready}
          columns={columns}
          searched={q !== ""}
          onClearSearch={() => {
            setDraft("");
            update({ q: undefined });
          }}
        />
      </div>
      {selected !== null && canCurate ? (
        <AddAbbreviationDialog
          open={adding}
          onOpenChange={setAdding}
          organizationId={selected.id}
          organizationName={selected.display_name}
        />
      ) : null}
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(open) => {
          if (!open) setRemoving(null);
        }}
        title={copy.removeTitle(removing?.abbr ?? "")}
        body={copy.removeBody(
          orgName(removing?.organization_id ?? null),
          removing?.abbr ?? "",
          removing?.expansion ?? "",
        )}
        confirmLabel={copy.remove}
        dismissLabel={copy.keep}
        busyLabel={copy.removing}
        onConfirm={async () => {
          if (removing?.id) await remove.mutateAsync(removing.id);
        }}
      />
    </>
  );
}
