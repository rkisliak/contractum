// /glossary/review: the proposals the caller may approve or reject, oldest first, in keyset pages
// with "Load more proposals" and no total. Columns: Proposal (the term name linking to its review
// page, then "New term" or "Change to version x.y"), Change (breaking or minor; empty for a new
// term), Flags ("Your proposal" for a Global
// admin's own, "Classification lowered"; an empty cell when none), Scope, Proposed by and Waiting
// since ("3 days", the full date as the hover text). Below 768px only Proposal and Waiting since
// stay, and the badges follow in the Proposal cell. The server trims the list to the caller's
// approve scope; the review page and the API re-check every decision.
import { Link } from "@tanstack/react-router";
import { Inbox } from "lucide-react";
import type { GlossaryReviewQueueItem } from "@/api/types";
import { StatusBadge } from "@/components/Badge/status";
import { Breakable } from "@/components/Breakable";
import { DataTable, type Column } from "@/components/DataTable";
import { PageHeader } from "@/components/PageHeader";
import { PrincipalName } from "@/components/PrincipalName";
import { ProblemAlert } from "@/components/ProblemAlert";
import { EmptyState, Skeleton } from "@/components/states";
import { formatDateTime } from "@/features/folders/FolderOverview";
import gov from "@/features/governance/gov.module.css";
import { cx } from "@/lib/cx";
import { problemOf } from "@/lib/unexpected";
import { useReviewQueue } from "./api";
import { glossaryCopy } from "./copy";
import { useScopeLabel } from "./TermOverview";
import styles from "./glossary.module.css";

const copy = glossaryCopy.review;

/** The badge of the server's change verdict: breaking, minor or a new term. */
export function ChangeBadge({ change }: Readonly<{ change: string }>) {
  if (change === "breaking") return <StatusBadge status="change-breaking" />;
  if (change === "new") return <StatusBadge status="change-new" />;
  return <StatusBadge status="change-minor" />;
}

/** The flags a proposal carries; nothing at all when it carries none. */
export function ProposalFlags({
  flags,
}: Readonly<{
  flags: GlossaryReviewQueueItem["flags"];
}>) {
  if (!flags.own && !flags.classification_lowered) return null;
  return (
    <span className={styles.badgeRow}>
      {flags.own ? <StatusBadge status="your-proposal" /> : null}
      {flags.classification_lowered ? (
        <StatusBadge status="classification-lowered" />
      ) : null}
    </span>
  );
}

/** How long a proposal has waited, from `now`: "3 days", "5 hours", "12 minutes". */
export function waitedFor(proposedAt: string, now: number = Date.now()) {
  const minutes = Math.floor((now - new Date(proposedAt).getTime()) / 60_000);
  return copy.waited(Number.isNaN(minutes) ? 0 : minutes);
}

function ProposalCell({ row }: Readonly<{ row: GlossaryReviewQueueItem }>) {
  return (
    <div className={styles.termCell}>
      <Link
        to="/glossary/review/$versionId"
        params={{ versionId: row.version_id }}
        className={cx(gov.rowLink, styles.termName)}
      >
        {row.name}
      </Link>
      <p className={styles.matched}>
        {row.base_version === null
          ? copy.newTerm
          : copy.changeTo(row.base_version)}
      </p>
      <span className={styles.phoneBadges}>
        <span className={styles.badgeRow}>
          {row.computed_change === "new" ? null : (
            <ChangeBadge change={row.computed_change} />
          )}
          {row.flags.own ? <StatusBadge status="your-proposal" /> : null}
          {row.flags.classification_lowered ? (
            <StatusBadge status="classification-lowered" />
          ) : null}
        </span>
      </span>
    </div>
  );
}

function queueColumns(
  scopeOf: ReturnType<typeof useScopeLabel>,
): Column<GlossaryReviewQueueItem>[] {
  return [
    {
      id: "proposal",
      header: copy.proposal,
      rowHeader: true,
      cell: (row) => <ProposalCell row={row} />,
    },
    {
      id: "change",
      header: copy.change,
      hideBelow: 768,
      // A new term is no change: line 2 of its Proposal cell already reads "New term".
      cell: (row) =>
        row.computed_change === "new" ? null : (
          <ChangeBadge change={row.computed_change} />
        ),
    },
    {
      id: "flags",
      header: copy.flags,
      hideBelow: 768,
      cell: (row) => <ProposalFlags flags={row.flags} />,
    },
    {
      id: "scope",
      header: copy.scope,
      hideBelow: 768,
      cell: (row) => {
        const label = scopeOf(row.folder_id);
        return label === glossaryCopy.companyWide ? (
          <span className={styles.oneLine}>{label}</span>
        ) : (
          <Breakable text={label} />
        );
      },
    },
    {
      id: "proposed-by",
      header: copy.proposedBy,
      hideBelow: 768,
      cell: (row) => <PrincipalName id={row.proposed_by} />,
    },
    {
      id: "waiting",
      header: copy.waitingSince,
      nowrap: true,
      cell: (row) => (
        <span title={formatDateTime(row.proposed_at)}>
          {waitedFor(row.proposed_at)}
        </span>
      ),
    },
  ];
}

export function ReviewQueuePage() {
  const list = useReviewQueue();
  const scopeOf = useScopeLabel();
  const columns = queueColumns(scopeOf);

  let body;
  if (list.error)
    body = (
      <ProblemAlert problem={problemOf(list.error)} onRetry={list.refetch} />
    );
  else if (list.isPending) body = <Skeleton label={copy.loading} rows={4} />;
  else if (list.rows.length === 0)
    body = (
      <EmptyState
        icon={Inbox}
        heading={copy.emptyHeading}
        body={copy.emptyBody}
      />
    );
  else
    body = (
      <DataTable
        caption={copy.caption}
        captionHidden
        columns={columns}
        rows={list.rows}
        getRowId={(row) => row.version_id}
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

  return (
    <>
      <PageHeader
        title={copy.title}
        description={copy.description}
        breadcrumbs={[
          { label: "Home", to: "/" },
          { label: glossaryCopy.title, to: "/glossary/terms" },
        ]}
      />
      {body}
    </>
  );
}
