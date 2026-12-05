// The term page Versions tab: every version the caller may see, newest first (Version, Change,
// State, Proposed by, Decided by, Date). A rejected row shows its reason on line 2, and a rejected
// or withdrawn proposal reads "Based on x.y" because it never became that number. With two or
// more versions a compare bar (From, To, Compare versions) writes `?from=&to=` (version ids), and
// TermDiff shows what changed, so a shared link restores the comparison.
import { useState, type ReactNode } from "react";
import type { GlossaryTermVersionListItem } from "@/api/types";
import { Alert } from "@/components/Alert";
import { StatusBadge } from "@/components/Badge/status";
import { Button } from "@/components/Button";
import { DataTable, type Column } from "@/components/DataTable";
import { SelectField } from "@/components/form";
import { PrincipalName } from "@/components/PrincipalName";
import { ProblemAlert } from "@/components/ProblemAlert";
import { Skeleton } from "@/components/states";
import { formatDateTime } from "@/features/folders/FolderOverview";
import { problemOf } from "@/lib/unexpected";
import { useTerm, useTermVersions } from "./api";
import { glossaryCopy, termStateLabel } from "./copy";
import { TermBadges } from "./TermBadges";
import { TermDiff } from "./TermDiff";
import styles from "./TermPage.module.css";

const copy = glossaryCopy.versions;

export type VersionsSearch = { from?: string; to?: string };

/** The states a version reaches without becoming its number. */
const UNRELEASED_ENDS = new Set(["rejected", "withdrawn"]);
const RELEASED = new Set(["approved", "superseded"]);

type Row = GlossaryTermVersionListItem;

/**
 * How a version is named: its number, or for a rejected or withdrawn proposal the released version
 * it was based on (the nearest older released row; rows are newest first).
 */
export function versionName(
  row: Row,
  rows: readonly Row[],
  hasMore: boolean,
): string {
  if (!UNRELEASED_ENDS.has(row.state)) return row.version;
  const index = rows.indexOf(row);
  const base = rows.slice(index + 1).find((older) => RELEASED.has(older.state));
  if (base) return copy.basedOn(base.version);
  return hasMore ? copy.basedOnEarlier : copy.firstProposal;
}

const CHANGE_BADGES = {
  breaking: "change-breaking",
  minor: "change-minor",
  new: "change-new",
} as const;

/** How a version changed the term: Breaking change, Minor change or New term. */
export function ChangeBadge({ change }: { change: string }) {
  return change in CHANGE_BADGES ? (
    <StatusBadge status={CHANGE_BADGES[change as keyof typeof CHANGE_BADGES]} />
  ) : (
    <>{termStateLabel(change)}</>
  );
}

/** The decision flags: Self-approved and Classification lowered, each only when set. */
export function DecisionFlags({
  selfApproved,
  classificationLowered,
}: Readonly<{
  selfApproved: boolean | null | undefined;
  classificationLowered: boolean | null | undefined;
}>) {
  if (!selfApproved && !classificationLowered) return null;
  return (
    <span className={styles.flags}>
      {selfApproved ? <StatusBadge status="self-approved" /> : null}
      {classificationLowered ? (
        <StatusBadge status="classification-lowered" />
      ) : null}
    </span>
  );
}

function versionColumns(nameOf: (row: Row) => string): Column<Row>[] {
  return [
    {
      id: "version",
      header: copy.version,
      rowHeader: true,
      cell: (row) => (
        <span className={styles.versionCell}>
          <span>{nameOf(row)}</span>
          {row.state === "rejected" && row.decision_reason ? (
            <span className={styles.reason}>
              {copy.reason(row.decision_reason)}
            </span>
          ) : null}
          {/* Below 768px the State, Change and Decided by columns leave; their badges follow here. */}
          <span className={styles.phoneOnly}>
            <TermBadges state={row.state} />
            <ChangeBadge change={row.change_type} />
            <DecisionFlags
              selfApproved={row.self_approved}
              classificationLowered={row.classification_lowered}
            />
          </span>
        </span>
      ),
    },
    {
      id: "change",
      header: copy.change,
      hideBelow: 768,
      cell: (row) => <ChangeBadge change={row.change_type} />,
    },
    {
      id: "state",
      header: copy.state,
      hideBelow: 768,
      cell: (row) => <TermBadges state={row.state} />,
    },
    {
      id: "proposed",
      header: copy.proposedBy,
      hideBelow: 1280,
      cell: (row) => <PrincipalName id={row.proposed_by} />,
    },
    {
      id: "decided",
      header: copy.decidedBy,
      hideBelow: 768,
      cell: (row) => (
        <span className={styles.decided}>
          {row.decided_by ? <PrincipalName id={row.decided_by} /> : null}
          <DecisionFlags
            selfApproved={row.self_approved}
            classificationLowered={row.classification_lowered}
          />
        </span>
      ),
    },
    {
      id: "date",
      header: copy.date,
      cell: (row) => formatDateTime(row.decided_at ?? row.proposed_at),
    },
  ];
}

export function TermVersions({
  termId,
  search,
  onSearchChange,
}: Readonly<{
  termId: string;
  search: VersionsSearch;
  onSearchChange: (next: VersionsSearch) => void;
}>) {
  const term = useTerm(termId);
  const versions = useTermVersions(termId);
  const rows = versions.rows;

  if (versions.error)
    return (
      <ProblemAlert
        problem={problemOf(versions.error)}
        onRetry={versions.refetch}
      />
    );
  if (versions.isPending) return <Skeleton label={copy.loading} rows={4} />;

  const nameOf = (row: Row) => versionName(row, rows, versions.hasMore);
  const columns = versionColumns(nameOf);

  const relatedNames = new Map(
    (term.data?.related ?? []).map((item) => [item.id, item.name]),
  );
  const from = rows.find((row) => row.id === search.from);
  const to = rows.find((row) => row.id === search.to);
  const asked = search.from !== undefined && search.to !== undefined;
  let comparison: ReactNode = null;
  if (asked && from && to)
    comparison =
      from.id === to.id ? (
        <p className={styles.muted}>{copy.sameVersion}</p>
      ) : (
        <TermDiff
          from={from}
          to={to}
          fromLabel={nameOf(from)}
          toLabel={nameOf(to)}
          relatedNames={relatedNames}
        />
      );
  else if (asked && rows.length >= 2 && versions.hasMore)
    comparison = <Alert intent="info">{copy.notLoaded}</Alert>;

  return (
    <div className={styles.tab}>
      {rows.length >= 2 ? (
        <CompareBar
          // A new link (Open proposal, a shared URL) resets the choices to what it names.
          key={`${search.from ?? ""}:${search.to ?? ""}`}
          rows={rows}
          nameOf={nameOf}
          search={search}
          onCompare={onSearchChange}
        />
      ) : null}
      {comparison}
      <DataTable
        caption={copy.caption}
        captionHidden
        columns={columns}
        rows={rows}
        getRowId={(row) => row.id}
        loadMore={{
          hasMore: versions.hasMore,
          isLoadingMore: versions.isLoadingMore,
          onLoadMore: versions.loadMore,
          error: versions.pageError,
          label: copy.loadMore,
          busyLabel: copy.loadingMore,
        }}
      />
    </div>
  );
}

function CompareBar({
  rows,
  nameOf,
  search,
  onCompare,
}: Readonly<{
  rows: readonly Row[];
  nameOf: (row: Row) => string;
  search: VersionsSearch;
  onCompare: (next: VersionsSearch) => void;
}>) {
  const known = (id: string | undefined) =>
    id !== undefined && rows.some((row) => row.id === id);
  // Default: the newest version against the one before it.
  const [from, setFrom] = useState(
    known(search.from) ? (search.from ?? "") : (rows[1]?.id ?? ""),
  );
  const [to, setTo] = useState(
    known(search.to) ? (search.to ?? "") : (rows[0]?.id ?? ""),
  );
  const options = rows.map((row) => ({
    value: row.id,
    label: `${nameOf(row)} · ${termStateLabel(row.state)}`,
  }));
  return (
    <form
      className={styles.compareBar}
      aria-label={copy.compareLabel}
      onSubmit={(event) => {
        event.preventDefault();
        onCompare({ from, to });
      }}
    >
      <div className={styles.compareField}>
        <SelectField
          id="term-compare-from"
          label={copy.from}
          options={options}
          value={from}
          onChange={(event) => {
            setFrom(event.target.value);
          }}
        />
      </div>
      <div className={styles.compareField}>
        <SelectField
          id="term-compare-to"
          label={copy.to}
          options={options}
          value={to}
          onChange={(event) => {
            setTo(event.target.value);
          }}
        />
      </div>
      <Button type="submit" variant="secondary" size="small">
        {copy.compare}
      </Button>
    </form>
  );
}
