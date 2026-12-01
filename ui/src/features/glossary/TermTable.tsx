// The terms table of /glossary/terms: one merged Term cell that reads like a dictionary entry
// (the name as a link, the meaning on line 2, the search match on line 3; below 768px the
// classification and PII badges follow), then Type, Classification, State and Scope. Type and
// Scope leave the table below 1280px and Classification below 768px (header and cells together).
// Keyset pages with "Load more terms" and no total, so the list never says how many terms exist.
// The order is the server's (by name, or by relevance while searching): no client-side sorting,
// which would reorder only the loaded page. Term text comes from other users and renders as
// plain text only.
import { Link } from "@tanstack/react-router";
import { BookOpenText } from "lucide-react";
import type { ReactNode } from "react";
import type { GlossaryTermListItem } from "@/api/types";
import { Breakable } from "@/components/Breakable";
import { DataTable, type Column } from "@/components/DataTable";
import { ProblemAlert } from "@/components/ProblemAlert";
import { EmptyState, Skeleton } from "@/components/states";
import { useFolderPathLabel } from "@/features/folders/FolderSelect";
import { cx } from "@/lib/cx";
import { problemOf } from "@/lib/unexpected";
import type { useTermList } from "./api";
import { glossaryCopy } from "./copy";
import { TermBadges } from "./TermBadges";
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
        // Clamped to one line (two on phones): the full preview is the hover text.
        <p className={styles.meaning} title={term.meaning_preview}>
          {term.meaning_preview}
        </p>
      ) : null}
      {match ? (
        <p className={styles.matched}>
          {match.kind === "synonym"
            ? glossaryCopy.matchedSynonym(match.value)
            : glossaryCopy.matchedAbbreviation(match.value)}
        </p>
      ) : null}
      <span className={styles.phoneBadges}>
        <TermBadges classification={term.classification} pii={term.pii} />
      </span>
    </div>
  );
}

/** A format this short stays on one line ("C-NNNNNN" never breaks at its hyphen). */
const SHORT_FORMAT = 24;

function TypeCell({ term }: { term: GlossaryTermListItem }) {
  const format = term.format;
  return (
    <span>
      {term.logical_type}
      {format ? (
        <span className={styles.subtle}>
          {" · "}
          <span className={cx(format.length <= SHORT_FORMAT && styles.oneLine)}>
            {format}
          </span>
        </span>
      ) : null}
    </span>
  );
}

export function TermTable({
  list,
  filtered,
  emptyBody,
  emptyAction,
  clearFilters,
}: {
  list: ReturnType<typeof useTermList>;
  /** Any filter is set: an empty answer means "no match", not "no terms". */
  filtered: boolean;
  /** The no-terms body for the caller (proposer or reader). */
  emptyBody: string;
  /** The no-terms action for a proposer ("Propose term"). */
  emptyAction?: ReactNode;
  clearFilters: ReactNode;
}) {
  const pathOf = useFolderPathLabel();
  const scopeLabel = (folderId: string) => {
    const path = pathOf(folderId);
    return path === "Root" ? glossaryCopy.companyWide : path;
  };
  const columns: Column<GlossaryTermListItem>[] = [
    {
      id: "term",
      header: glossaryCopy.termColumn,
      rowHeader: true,
      cell: (row) => <TermCell term={row} />,
    },
    {
      id: "type",
      header: glossaryCopy.typeColumn,
      hideBelow: 1280,
      cell: (row) => <TypeCell term={row} />,
    },
    {
      id: "classification",
      header: glossaryCopy.classificationColumn,
      hideBelow: 768,
      cell: (row) => (
        <TermBadges classification={row.classification} pii={row.pii} />
      ),
    },
    {
      id: "state",
      header: glossaryCopy.stateColumn,
      cell: (row) => <TermBadges state={row.state} overdue={row.overdue} />,
    },
    {
      id: "scope",
      header: glossaryCopy.scopeColumn,
      hideBelow: 1280,
      cell: (row) => {
        const label = scopeLabel(row.folder_id);
        // "Company-wide" never breaks at its hyphen; a path wraps after its separators.
        return label === glossaryCopy.companyWide ? (
          <span className={styles.oneLine}>{label}</span>
        ) : (
          <Breakable text={label} />
        );
      },
    },
  ];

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
        action={emptyAction}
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
