// The term page History tab: who changed the term and when, newest first (When, Who, Action,
// Details). The API answers only holders of glossary:read in the term's folder, so the tab is
// hidden for everyone else and a direct link renders NotAvailable without a request. Details show
// only named, allow-listed fields (version, change, changed field names, decision flags, review
// date, replacement term); the history never carries the meaning, examples or a reason, and this
// screen reads no other key.
import { Link } from "@tanstack/react-router";
import type { GlossaryTermHistoryItem } from "@/api/types";
import { DataTable, type Column } from "@/components/DataTable";
import { PrincipalName } from "@/components/PrincipalName";
import { ProblemAlert } from "@/components/ProblemAlert";
import { EmptyState, NotAvailable, Skeleton } from "@/components/states";
import { formatDateTime } from "@/features/folders/FolderOverview";
import { problemOf } from "@/lib/unexpected";
import { useTerm, useTermHistory } from "./api";
import {
  formatDay,
  glossaryCopy,
  historyActionLabel,
  termFieldLabel,
} from "./copy";
import { useTermFolderCapabilities } from "./TermPage";
import { ChangeBadge, DecisionFlags } from "./TermVersions";
import styles from "./TermPage.module.css";

const copy = glossaryCopy.history;

// The events that set the review date; every other event only carries the date it left alone.
const SETS_REVIEW_DATE = new Set([
  "glossary_term.version_approved",
  "glossary_term.review_confirmed",
]);

function Details({ item }: Readonly<{ item: GlossaryTermHistoryItem }>) {
  const fields = item.changed_fields.map(termFieldLabel);
  return (
    <span className={styles.details}>
      {item.version !== null || item.change_type !== null ? (
        <span className={styles.flags}>
          {item.version !== null ? (
            <span>{glossaryCopy.version(item.version)}</span>
          ) : null}
          {item.change_type !== null ? (
            <ChangeBadge change={item.change_type} />
          ) : null}
        </span>
      ) : null}
      {fields.length > 0 ? (
        <span>{copy.changedFields(fields.join(", "))}</span>
      ) : null}
      <DecisionFlags
        selfApproved={item.self_approved}
        classificationLowered={item.classification_lowered}
      />
      {item.review_by !== null && SETS_REVIEW_DATE.has(item.action) ? (
        <span>{glossaryCopy.term.reviewByFact(formatDay(item.review_by))}</span>
      ) : null}
      {item.replaced_by_term_id !== null ? (
        <Link
          to="/glossary/terms/$termId"
          params={{ termId: item.replaced_by_term_id }}
          className={styles.link}
        >
          {copy.replacedBy}
        </Link>
      ) : null}
    </span>
  );
}

export function TermHistory({ termId }: Readonly<{ termId: string }>) {
  const term = useTerm(termId);
  const caps = useTermFolderCapabilities(term.data?.folder_id);
  const allowed = caps.can("glossary:read");
  const history = useTermHistory(termId, allowed);

  if (term.data === undefined || caps.isPending)
    return <Skeleton label={copy.loading} rows={4} />;
  if (!allowed) return <NotAvailable what={copy.notAvailable} />;
  if (history.error)
    return (
      <ProblemAlert
        problem={problemOf(history.error)}
        onRetry={history.refetch}
      />
    );
  if (history.isPending) return <Skeleton label={copy.loading} rows={4} />;
  if (history.rows.length === 0)
    return <EmptyState heading={copy.emptyHeading} body={copy.emptyBody} />;

  const columns: Column<GlossaryTermHistoryItem>[] = [
    {
      id: "when",
      header: copy.when,
      cell: (item) => formatDateTime(item.occurred_at),
    },
    {
      id: "who",
      header: copy.who,
      cell: (item) => <PrincipalName id={item.actor.id} />,
    },
    {
      id: "action",
      header: copy.action,
      rowHeader: true,
      cell: (item) => historyActionLabel(item.action),
    },
    {
      id: "details",
      header: copy.details,
      cell: (item) => <Details item={item} />,
    },
  ];
  return (
    <DataTable
      caption={copy.caption}
      captionHidden
      columns={columns}
      rows={history.rows}
      getRowId={(item) => item.id}
      loadMore={{
        hasMore: history.hasMore,
        isLoadingMore: history.isLoadingMore,
        onLoadMore: history.loadMore,
        error: history.pageError,
        label: copy.loadMore,
        busyLabel: copy.loadingMore,
      }}
    />
  );
}
