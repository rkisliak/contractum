// /glossary/overdue: approved terms the caller owns (itself or through a group) or approves whose
// review date has passed, most overdue first, in keyset pages with "Load more terms". Columns: Term,
// Scope, Owner, Review by (the date, then "{n} days overdue" in warning text with a calendar icon)
// and the action cell: "Confirm still valid", which opens the shared dialog, and the row menu with
// "Propose change" where the caller may propose in the term's folder (no menu elsewhere). Below 768px Term, Review by
// and the action stay. An overdue term stays fully usable; the API decides every confirmation.
import { Link, useNavigate } from "@tanstack/react-router";
import { CalendarCheck, CalendarClock, Ellipsis, Plus } from "lucide-react";
import { useState } from "react";
import type { GlossaryOverdueItem } from "@/api/types";
import { Breakable } from "@/components/Breakable";
import { Button, IconButton } from "@/components/Button";
import { DataTable, type Column } from "@/components/DataTable";
import { Menu } from "@/components/Menu";
import { ProblemAlert } from "@/components/ProblemAlert";
import { EmptyState, Skeleton } from "@/components/states";
import { useHeldAccess } from "@/features/access/useHeldAccess";
import { useFolderList } from "@/features/folders/api";
import gov from "@/features/governance/gov.module.css";
import { cx } from "@/lib/cx";
import { problemOf } from "@/lib/unexpected";
import { useOverdue } from "./api";
import { ConfirmValidDialog } from "./ConfirmValidDialog";
import { formatDay, glossaryCopy } from "./copy";
import { GlossaryListHeader } from "./GlossaryPage";
import { proposableFolders } from "./TermForm";
import { OwnerName } from "./owner";
import { useScopeLabel } from "./TermOverview";
import styles from "./glossary.module.css";

const copy = glossaryCopy.overdue;

/** "30 Nov 2026", then "3 days overdue" in warning text with its icon. */
export function OverdueBy({
  reviewBy,
  days,
}: Readonly<{
  reviewBy: string;
  days: number;
}>) {
  return (
    <div className={styles.termCell}>
      <span className={styles.oneLine}>{formatDay(reviewBy)}</span>
      <span className={styles.overdue}>
        <CalendarClock size={16} strokeWidth={2} aria-hidden="true" />
        {copy.daysOverdue(days)}
      </span>
    </div>
  );
}

/**
 * The folders the caller may propose a change in (glossary:propose there or inherited from above),
 * so "Propose change" shows only where the form would accept it. The API checks the folder again.
 */
export function useProposableFolderIds(): ReadonlySet<string> {
  const held = useHeldAccess();
  const folders = useFolderList();
  if (held.data === undefined || folders.data === undefined) return new Set();
  return new Set(
    proposableFolders(folders.data.folders, held.data).map((f) => f.id),
  );
}

function overdueColumns({
  scopeOf,
  proposable,
  onConfirm,
  onPropose,
}: {
  scopeOf: ReturnType<typeof useScopeLabel>;
  proposable: ReadonlySet<string>;
  onConfirm: (row: GlossaryOverdueItem) => void;
  onPropose: (termId: string) => void;
}): Column<GlossaryOverdueItem>[] {
  return [
    {
      id: "term",
      header: copy.term,
      rowHeader: true,
      cell: (row) => (
        <Link
          to="/glossary/terms/$termId"
          params={{ termId: row.term_id }}
          className={cx(gov.rowLink, styles.termName)}
        >
          {row.name}
        </Link>
      ),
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
      id: "owner",
      header: copy.owner,
      hideBelow: 768,
      cell: (row) => <OwnerName owner={row.owner} />,
    },
    {
      id: "review-by",
      header: copy.reviewBy,
      cell: (row) => (
        <OverdueBy reviewBy={row.review_by} days={row.days_overdue} />
      ),
    },
    {
      id: "action",
      header: copy.action,
      align: "end",
      nowrap: true,
      cell: (row) => (
        <span className={styles.rowActions}>
          <Button
            variant="secondary"
            size="small"
            icon={CalendarCheck}
            onClick={() => {
              onConfirm(row);
            }}
          >
            {glossaryCopy.confirm.action}
          </Button>
          {proposable.has(row.folder_id) ? (
            <Menu
              trigger={
                <IconButton
                  icon={Ellipsis}
                  aria-label={glossaryCopy.proposals.actionsFor(row.name)}
                  variant="ghost"
                  size={32}
                />
              }
              items={[
                {
                  label: glossaryCopy.form.proposeChange,
                  icon: Plus,
                  onSelect: () => {
                    onPropose(row.term_id);
                  },
                },
              ]}
            />
          ) : null}
        </span>
      ),
    },
  ];
}

export function OverduePage() {
  const list = useOverdue();
  const scopeOf = useScopeLabel();
  const navigate = useNavigate();
  const proposable = useProposableFolderIds();
  const [confirming, setConfirming] = useState<GlossaryOverdueItem | null>(
    null,
  );

  const columns = overdueColumns({
    scopeOf,
    proposable,
    onConfirm: setConfirming,
    onPropose: (termId) => {
      void navigate({
        to: "/glossary/terms/$termId/edit",
        params: { termId },
      });
    },
  });

  let body;
  if (list.error)
    body = (
      <ProblemAlert problem={problemOf(list.error)} onRetry={list.refetch} />
    );
  else if (list.isPending) body = <Skeleton label={copy.loading} rows={4} />;
  else if (list.rows.length === 0)
    body = (
      <EmptyState
        icon={CalendarCheck}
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
        getRowId={(row) => row.term_id}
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
      <GlossaryListHeader
        documentTitle={glossaryCopy.tabs.overdue}
        // The empty state already says whose terms appear here: no second sentence above it.
        description={list.rows.length > 0 ? copy.description : undefined}
      />
      {body}
      {confirming ? (
        <ConfirmValidDialog
          open
          onOpenChange={(open) => {
            if (!open) setConfirming(null);
          }}
          termId={confirming.term_id}
          name={confirming.name}
        />
      ) : null}
    </>
  );
}
