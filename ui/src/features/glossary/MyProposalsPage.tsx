// /glossary/proposals: every proposal the caller made, newest first, in keyset pages with "Load
// more proposals" and no total. Columns: Term (the name linking to the term page, then "New term"
// or "Change to version x.y"), Change, Scope, State (a rejected row adds "Reason: {text}" under its
// badge) and Updated. The row menu "Actions for {name}" holds "Withdraw proposal" while the server
// marks the proposal withdrawable and "Propose again" for a rejected one, which opens the form
// pre-filled with the rejected values. Below 768px Term (with the state under the name) and the
// row menu stay. There is no
// filter: the list is short and the State badge reads at a glance. The API answers only the
// caller's own proposals and decides every withdrawal again.
import { Link, useNavigate } from "@tanstack/react-router";
import { Ellipsis, FilePlus2, Pencil, Undo2 } from "lucide-react";
import { useState } from "react";
import type { GlossaryMyProposalItem } from "@/api/types";
import { Breakable } from "@/components/Breakable";
import { IconButton } from "@/components/Button";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { DataTable, type Column } from "@/components/DataTable";
import { Menu, type MenuItem } from "@/components/Menu";
import { ProblemAlert } from "@/components/ProblemAlert";
import { EmptyState, Skeleton } from "@/components/states";
import { useToast } from "@/components/Toast";
import { holdsAny, useHeldAccess } from "@/features/access/useHeldAccess";
import gov from "@/features/governance/gov.module.css";
import { cx } from "@/lib/cx";
import { problemOf } from "@/lib/unexpected";
import { useMyProposals, useWithdrawProposal } from "./api";
import { formatDay, glossaryCopy } from "./copy";
import { GlossaryListHeader, ProposeTermLink } from "./GlossaryPage";
import { ChangeBadge } from "./ReviewQueuePage";
import { TermBadges } from "./TermBadges";
import { useScopeLabel } from "./TermOverview";
import styles from "./glossary.module.css";

const copy = glossaryCopy.proposals;

/** When the proposal last changed: its decision, else its submission. */
function updatedAt(row: GlossaryMyProposalItem): string {
  return row.decided_at ?? row.proposed_at;
}

/**
 * "Withdraw the proposal for {name}?": the danger confirm shared by My proposals and the term page.
 * Success toasts "Proposal withdrawn"; every glossary list and the queue count refresh.
 */
export function WithdrawDialog({
  target,
  onClose,
}: Readonly<{
  target: { versionId: string; name: string } | null;
  onClose: () => void;
}>) {
  const toast = useToast();
  const withdraw = useWithdrawProposal();
  return (
    <ConfirmDialog
      open={target !== null}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
      title={copy.withdrawTitle(target?.name ?? "")}
      body={copy.withdrawBody}
      confirmLabel={copy.withdraw}
      dismissLabel={copy.keepProposal}
      busyLabel={copy.withdrawing}
      onConfirm={async () => {
        if (target === null) return;
        await withdraw.mutateAsync(target.versionId);
        toast({ title: copy.withdrawn });
      }}
    />
  );
}

function TermCell({ row }: Readonly<{ row: GlossaryMyProposalItem }>) {
  return (
    <div className={styles.termCell}>
      <Link
        to="/glossary/terms/$termId"
        params={{ termId: row.term_id }}
        className={cx(gov.rowLink, styles.termName)}
      >
        {row.name}
      </Link>
      <p className={styles.matched}>
        {row.base_version === null
          ? glossaryCopy.review.newTerm
          : glossaryCopy.review.changeTo(row.base_version)}
      </p>
      <span className={styles.phoneBadges}>
        <StateCell row={row} />
      </span>
    </div>
  );
}

function StateCell({ row }: Readonly<{ row: GlossaryMyProposalItem }>) {
  return (
    <div className={styles.termCell}>
      <TermBadges state={row.state} />
      {row.state === "rejected" && row.rejection_reason ? (
        <p className={styles.reason}>{copy.reason(row.rejection_reason)}</p>
      ) : null}
    </div>
  );
}

function proposalColumns(
  scopeOf: ReturnType<typeof useScopeLabel>,
  rowActions: (row: GlossaryMyProposalItem) => MenuItem[],
): Column<GlossaryMyProposalItem>[] {
  return [
    {
      id: "term",
      header: copy.term,
      rowHeader: true,
      cell: (row) => <TermCell row={row} />,
    },
    {
      id: "change",
      header: copy.change,
      hideBelow: 768,
      // A new term is no change: line 2 of its Term cell already reads "New term".
      cell: (row) =>
        row.computed_change === "new" ? null : (
          <ChangeBadge change={row.change_type || row.computed_change} />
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
      id: "state",
      header: copy.state,
      // Below 768px the state and the reason follow in the Term cell, so the name keeps the width.
      hideBelow: 768,
      cell: (row) => <StateCell row={row} />,
    },
    {
      id: "updated",
      header: copy.updated,
      hideBelow: 768,
      nowrap: true,
      cell: (row) => formatDay(updatedAt(row)),
    },
    {
      id: "actions",
      header: copy.actions,
      align: "end",
      nowrap: true,
      // No menu at all when the row offers nothing (an approved or withdrawn proposal).
      cell: (row) => {
        const items = rowActions(row);
        return items.length === 0 ? null : (
          <Menu
            trigger={
              <IconButton
                icon={Ellipsis}
                aria-label={copy.actionsFor(row.name)}
                variant="ghost"
                size={32}
              />
            }
            items={items}
          />
        );
      },
    },
  ];
}

export function MyProposalsPage() {
  const list = useMyProposals();
  const scopeOf = useScopeLabel();
  const navigate = useNavigate();
  const held = useHeldAccess();
  const canPropose =
    held.data !== undefined && holdsAny(held.data, "glossary:propose");
  const [withdrawing, setWithdrawing] = useState<{
    versionId: string;
    name: string;
  } | null>(null);

  function rowActions(row: GlossaryMyProposalItem): MenuItem[] {
    return [
      ...(row.state === "rejected"
        ? [
            {
              label: copy.proposeAgain,
              icon: row.base_version === null ? FilePlus2 : Pencil,
              onSelect: () => {
                // A rejected change is proposed again against the approved term; a rejected new
                // term is proposed again as a new term in the same folder.
                if (row.base_version !== null && row.term_state === "approved")
                  void navigate({
                    to: "/glossary/terms/$termId/edit",
                    params: { termId: row.term_id },
                    search: { again: row.version_id },
                  });
                else
                  void navigate({
                    to: "/glossary/terms/new",
                    search: { folder: row.folder_id, again: row.version_id },
                  });
              },
            },
          ]
        : []),
      ...(row.withdrawable
        ? [
            {
              label: copy.withdraw,
              icon: Undo2,
              danger: true,
              onSelect: () => {
                setWithdrawing({ versionId: row.version_id, name: row.name });
              },
            },
          ]
        : []),
    ];
  }

  const columns = proposalColumns(scopeOf, rowActions);

  let body;
  if (list.error)
    body = (
      <ProblemAlert problem={problemOf(list.error)} onRetry={list.refetch} />
    );
  else if (list.isPending) body = <Skeleton label={copy.loading} rows={4} />;
  else if (list.rows.length === 0)
    body = (
      <EmptyState
        icon={FilePlus2}
        heading={copy.emptyHeading}
        body={copy.emptyBody}
        action={canPropose ? <ProposeTermLink /> : undefined}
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
      <GlossaryListHeader documentTitle={glossaryCopy.tabs.proposals} />
      {body}
      <WithdrawDialog
        target={withdrawing}
        onClose={() => {
          setWithdrawing(null);
        }}
      />
    </>
  );
}
