// Home's "Your glossary tasks": up to three cards, each only when it has something to show, and no
// section at all when none has. "Updates on your proposals" (proposers: decisions from the last 30
// days not yet dismissed, each with "Open proposal" and a dismiss button) spans the width on top;
// "Terms waiting for your review" (approvers: up to 5, footer "Open review queue ({n})") and "Terms
// overdue for review" (owners and data stewards: up to 5, each with "Confirm still valid") sit side
// by side from 1024px. "Glossary updates" (contract editors: contracts whose bound terms moved to a
// newer major or were deprecated, with Load more) spans the width below the updates. A card is
// asked for only when the caller's access could fill it. Alerts are
// in the app only; nothing is e-mailed.
import { Link } from "@tanstack/react-router";
import { X } from "lucide-react";
import { useState, type ReactNode } from "react";
import type {
  GlossaryNoticeItem,
  GlossaryOverdueItem,
  GlossaryReviewQueueItem,
} from "@/api/types";
import { IconButton, Button } from "@/components/Button";
import { Card } from "@/components/Card";
import { usePrincipalLabel } from "@/components/PrincipalName";
import { ProblemAlert } from "@/components/ProblemAlert";
import { holdsAny, useHeldAccess } from "@/features/access/useHeldAccess";
import { formatDateTime } from "@/features/folders/FolderOverview";
import { countLabel } from "@/features/shell/nav";
import gov from "@/features/governance/gov.module.css";
import { cx } from "@/lib/cx";
import { problemOf } from "@/lib/unexpected";
import {
  HOME_ROWS,
  useDismissNotice,
  useNotices,
  useOverdueHome,
  useReviewQueue,
  useReviewQueueSummary,
} from "./api";
import { ConfirmValidDialog } from "./ConfirmValidDialog";
import { GlossaryUpdatesCard } from "./GlossaryUpdatesNotice";
import { useHomeGlossaryUpdates } from "./meaningApi";
import { formatDay, glossaryCopy } from "./copy";
import { OverdueBy } from "./OverduePage";
import { ChangeBadge, waitedFor } from "./ReviewQueuePage";
import { useScopeLabel } from "./TermOverview";
import styles from "./GlossaryHomeTasks.module.css";

const copy = glossaryCopy.home;

function NoticeText({ notice }: Readonly<{ notice: GlossaryNoticeItem }>) {
  const by = usePrincipalLabel(notice.decided_by);
  if (notice.outcome === "approved")
    return (
      <>
        {copy.approved(
          notice.name,
          notice.version,
          by,
          formatDay(notice.decided_at),
        )}
      </>
    );
  return (
    <>
      {notice.reason
        ? copy.rejected(notice.name, notice.version, notice.reason)
        : copy.rejectedNoReason(notice.name, notice.version)}
    </>
  );
}

function UpdatesCard({
  items,
  more,
}: Readonly<{
  items: GlossaryNoticeItem[];
  more: boolean;
}>) {
  const dismiss = useDismissNotice();
  return (
    <Card
      header="band"
      title={copy.updatesCard}
      footer={
        more ? (
          <Link to="/glossary/proposals" className={gov.rowLink}>
            {copy.seeAllProposals}
          </Link>
        ) : undefined
      }
    >
      <div className={styles.cardBody}>
        {dismiss.error ? (
          <ProblemAlert problem={problemOf(dismiss.error)} context="action" />
        ) : null}
        <ul className={styles.rows}>
          {items.map((notice) => (
            <li key={notice.version_id} className={styles.notice}>
              <p className={styles.noticeText}>
                <NoticeText notice={notice} />
              </p>
              <span className={styles.noticeActions}>
                <Link
                  to="/glossary/review/$versionId"
                  params={{ versionId: notice.version_id }}
                  className={gov.rowLink}
                >
                  {copy.openProposal}
                </Link>
                <IconButton
                  icon={X}
                  size={32}
                  variant="ghost"
                  aria-label={copy.dismiss(notice.name)}
                  onClick={() => {
                    dismiss.mutate(notice.version_id);
                  }}
                />
              </span>
            </li>
          ))}
        </ul>
      </div>
    </Card>
  );
}

function ReviewCard({
  items,
  pending,
}: Readonly<{
  items: GlossaryReviewQueueItem[];
  pending: number | undefined;
}>) {
  const scopeOf = useScopeLabel();
  const count = countLabel(pending ?? items.length) ?? String(items.length);
  return (
    <Card
      header="band"
      title={copy.reviewCard}
      footer={
        <Link to="/glossary/review" className={gov.rowLink}>
          {copy.openQueue(count)}
        </Link>
      }
    >
      <ul className={styles.rows}>
        {items.slice(0, HOME_ROWS).map((row) => (
          <li key={row.version_id} className={styles.row}>
            <span className={styles.rowMain}>
              <Link
                to="/glossary/review/$versionId"
                params={{ versionId: row.version_id }}
                className={cx(gov.rowLink, styles.name)}
              >
                {row.name}
              </Link>
              <span className={styles.facts}>
                {scopeOf(row.folder_id)}
                <span aria-hidden="true">·</span>
                <span title={formatDateTime(row.proposed_at)}>
                  {waitedFor(row.proposed_at)}
                </span>
              </span>
            </span>
            {row.computed_change === "new" ? null : (
              <ChangeBadge change={row.computed_change} />
            )}
          </li>
        ))}
      </ul>
    </Card>
  );
}

function OverdueCard({ items }: Readonly<{ items: GlossaryOverdueItem[] }>) {
  const [confirming, setConfirming] = useState<GlossaryOverdueItem | null>(
    null,
  );
  return (
    <Card
      header="band"
      title={copy.overdueCard}
      footer={
        <Link to="/glossary/overdue" className={gov.rowLink}>
          {copy.seeAllOverdue}
        </Link>
      }
    >
      <ul className={styles.rows}>
        {items.slice(0, HOME_ROWS).map((row) => (
          <li key={row.term_id} className={styles.row}>
            <span className={styles.rowMain}>
              <Link
                to="/glossary/terms/$termId"
                params={{ termId: row.term_id }}
                className={cx(gov.rowLink, styles.name)}
              >
                {row.name}
              </Link>
              <OverdueBy reviewBy={row.review_by} days={row.days_overdue} />
            </span>
            <Button
              variant="secondary"
              size="small"
              onClick={() => {
                setConfirming(row);
              }}
            >
              {glossaryCopy.confirm.action}
            </Button>
          </li>
        ))}
      </ul>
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
    </Card>
  );
}

/** A card whose request failed: its title and the problem with a retry. */
function FailedCard({
  title,
  error,
  onRetry,
}: Readonly<{
  title: string;
  error: unknown;
  onRetry: () => void;
}>) {
  return (
    <Card header="band" title={title}>
      <ProblemAlert problem={problemOf(error)} onRetry={onRetry} />
    </Card>
  );
}

// One slot per card: nothing, the failed card, or the card with something to show.
function updatesSlot(
  asked: boolean,
  notices: ReturnType<typeof useNotices>,
): ReactNode {
  if (!asked) return null;
  if (notices.error)
    return (
      <FailedCard
        title={copy.updatesCard}
        error={notices.error}
        onRetry={() => void notices.refetch()}
      />
    );
  if (!notices.data || notices.data.items.length === 0) return null;
  return (
    <UpdatesCard
      items={notices.data.items}
      more={notices.data.next_cursor !== null}
    />
  );
}

function reviewSlot(
  asked: boolean,
  queue: ReturnType<typeof useReviewQueue>,
  pending: number | undefined,
): ReactNode {
  if (!asked) return null;
  if (queue.error)
    return (
      <FailedCard
        title={copy.reviewCard}
        error={queue.error}
        onRetry={queue.refetch}
      />
    );
  if (queue.rows.length === 0) return null;
  return <ReviewCard items={queue.rows} pending={pending} />;
}

function overdueSlot(
  asked: boolean,
  overdue: ReturnType<typeof useOverdueHome>,
): ReactNode {
  if (!asked) return null;
  if (overdue.error)
    return (
      <FailedCard
        title={copy.overdueCard}
        error={overdue.error}
        onRetry={() => void overdue.refetch()}
      />
    );
  if (!overdue.data || overdue.data.items.length === 0) return null;
  return <OverdueCard items={overdue.data.items} />;
}

export function GlossaryHomeTasks() {
  const held = useHeldAccess();
  const propose =
    held.data !== undefined && holdsAny(held.data, "glossary:propose");
  const approve =
    held.data !== undefined && holdsAny(held.data, "glossary:approve");
  const notices = useNotices(propose);
  const queue = useReviewQueue(approve);
  const summary = useReviewQueueSummary(approve);
  const overdue = useOverdueHome(propose || approve);
  const edit =
    held.data !== undefined && holdsAny(held.data, "contract:update");
  const moved = useHomeGlossaryUpdates(edit);

  const updates = updatesSlot(propose, notices);
  const review = reviewSlot(approve, queue, summary.data);
  const stale = overdueSlot(propose || approve, overdue);

  // "Glossary updates" (contract editors): bound terms that moved on in contracts they may edit.
  const termUpdates: ReactNode =
    edit && (moved.error || moved.rows.length > 0) ? (
      <GlossaryUpdatesCard list={moved} />
    ) : null;

  if (
    updates === null &&
    review === null &&
    stale === null &&
    termUpdates === null
  )
    return null;
  return (
    <section aria-labelledby="glossary-tasks" className={styles.section}>
      <h2 id="glossary-tasks" className={styles.title}>
        {copy.section}
      </h2>
      {updates}
      {termUpdates}
      {review !== null || stale !== null ? (
        <div
          className={cx(
            styles.pair,
            review !== null && stale !== null && styles.two,
          )}
        >
          {review}
          {stale}
        </div>
      ) : null}
    </section>
  );
}
