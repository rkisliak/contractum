// The terms table of /glossary/terms: one merged Term cell that reads like a dictionary entry
// (the name as a link, the meaning on line 2, the search match on line 3) and the State column.
// Keyset pages with "Load more terms" and no total, so the list never says how many terms exist.
// Term text comes from other users and renders as plain text only.
import { Link } from "@tanstack/react-router";
import { BookOpenText } from "lucide-react";
import type { ReactNode } from "react";
import type { GlossaryTermListItem } from "@/api/types";
import { DataTable, type Column } from "@/components/DataTable";
import { ProblemAlert } from "@/components/ProblemAlert";
import { EmptyState, Skeleton } from "@/components/states";
import { cx } from "@/lib/cx";
import { problemOf } from "@/lib/unexpected";
import { useTermList, type TermListParams } from "./api";
import { glossaryCopy, termStateLabel } from "./copy";
import gov from "@/features/governance/gov.module.css";
import styles from "./glossary.module.css";

function TermCell({ term }: { term: GlossaryTermListItem }) {
  const match = term.matched;
  return (
    <div className={styles.termCell}>
      <Link
        to="/glossary/terms/$termId"
        params={{ termId: term.id }}
        className={cx(gov.rowLink, styles.termName)}
      >
        {term.name}
      </Link>
      {term.meaning_preview ? (
        <p className={styles.meaning}>{term.meaning_preview}</p>
      ) : null}
      {match ? (
        <p className={styles.matched}>
          {match.kind === "synonym"
            ? glossaryCopy.matchedSynonym(match.value)
            : glossaryCopy.matchedAbbreviation(match.value)}
        </p>
      ) : null}
    </div>
  );
}

const columns: Column<GlossaryTermListItem>[] = [
  {
    id: "term",
    header: glossaryCopy.termColumn,
    rowHeader: true,
    cell: (row) => <TermCell term={row} />,
  },
  {
    id: "state",
    header: glossaryCopy.stateColumn,
    nowrap: true,
    cell: (row) => termStateLabel(row.state),
  },
];

export function TermTable({
  params,
  filtered,
  emptyBody,
  clearFilters,
}: {
  params: TermListParams;
  /** Any filter is set: an empty answer means "no match", not "no terms". */
  filtered: boolean;
  /** The no-terms body for the caller (proposer or reader). */
  emptyBody: string;
  clearFilters: ReactNode;
}) {
  const list = useTermList(params);
  if (list.error)
    return (
      <ProblemAlert problem={problemOf(list.error)} onRetry={list.refetch} />
    );
  if (list.isPending)
    return <Skeleton label={glossaryCopy.loadingList} rows={4} />;
  if (list.rows.length === 0)
    return filtered ? (
      <EmptyState
        heading={glossaryCopy.noMatchHeading}
        body={glossaryCopy.noMatchBody}
        action={clearFilters}
      />
    ) : (
      <EmptyState
        icon={BookOpenText}
        heading={glossaryCopy.emptyHeading}
        body={emptyBody}
      />
    );
  return (
    <DataTable
      caption={glossaryCopy.tableCaption}
      captionHidden
      columns={columns}
      rows={list.rows}
      getRowId={(row) => row.id}
      loadMore={{
        hasMore: list.hasMore,
        isLoadingMore: list.isLoadingMore,
        onLoadMore: list.loadMore,
        error: list.pageError,
        label: glossaryCopy.loadMore,
        busyLabel: glossaryCopy.loadingMore,
      }}
    />
  );
}
