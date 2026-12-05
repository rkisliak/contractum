// /glossary/review/$versionId: one proposal for its reviewer. The header names "Review {name}"
// with the change, flag and state badges and, while the proposal waits, the actions the server's
// hints allow: "Approve version" ("Approve and flag" when the approval is flagged) and "Reject
// proposal". Warnings come first and only when they apply: the Global admin's own proposal, a
// lower classification (a data steward sees "Approve version" disabled with the reason, and can
// still reject), or the steward's own proposal (a neutral notice, no actions). A decided proposal
// shows who decided it and when instead of actions. The body: the Changes card (TermDiff against
// the approved version) or, for a new term, the Proposed term card; beside it the Proposal card
// (proposer, date, scope and the server's verdict with its reasons) and Similar terms (left out
// when there are none). The UI only follows the hints; the API decides every approval again. A
// hidden or unknown proposal is the one NotFound page. Term text renders as plain text.
import { useNavigate } from "@tanstack/react-router";
import { CircleCheck, CircleX } from "lucide-react";
import { useId, useState, type ReactNode } from "react";
import type { GlossaryProposalDetail, GlossaryTermVersion } from "@/api/types";
import { Alert } from "@/components/Alert";
import { Button } from "@/components/Button";
import { Card } from "@/components/Card";
import { NotFound } from "@/components/NotFound";
import { PageHeader } from "@/components/PageHeader";
import { PrincipalName, usePrincipalLabel } from "@/components/PrincipalName";
import { ProblemAlert } from "@/components/ProblemAlert";
import { Skeleton } from "@/components/states";
import { Tooltip } from "@/components/Tooltip";
import { VisuallyHidden } from "@/components/VisuallyHidden";
import { Breakable } from "@/components/Breakable";
import { isNotFound, problemOf } from "@/lib/unexpected";
import { useProposal } from "./api";
import { ApproveDialog } from "./ApproveDialog";
import {
  breakingReasons,
  CLASSIFICATION_MEANINGS,
  classificationLabel,
  formatDay,
  glossaryCopy,
  type Classification,
} from "./copy";
import { NearDuplicates } from "./NearDuplicates";
import { OwnerName } from "./owner";
import { RejectDialog } from "./RejectDialog";
import { ChangeBadge, ProposalFlags } from "./ReviewQueuePage";
import { TermBadges } from "./TermBadges";
import { TermDiff } from "./TermDiff";
import { Chips, Facts, useScopeLabel, Values } from "./TermOverview";
import overview from "./TermPage.module.css";
import styles from "./ReviewPage.module.css";

const copy = glossaryCopy.review;
const terms = glossaryCopy.overview;

/** The verdict in words: "Breaking: the logical type changed", "Minor change", "New term". */
export function computedChangeText(detail: GlossaryProposalDetail): string {
  if (detail.computed_change === "breaking")
    return copy.computedBreaking(breakingReasons(detail.reason_codes));
  if (detail.computed_change === "new") return copy.computedNew;
  return copy.computedMinor;
}

/** "From Confidential to Internal, and PII from yes to no." for a lowered proposal. */
export function downgradeText(detail: GlossaryProposalDetail): string {
  const base = detail.base;
  const proposal = detail.proposal;
  const classChanged =
    base !== null && base.classification !== proposal.classification;
  const piiDropped = base !== null && base.pii && !proposal.pii;
  return copy.downgradeChange(
    classChanged ? classificationLabel(base.classification) : null,
    classChanged ? classificationLabel(proposal.classification) : null,
    piiDropped,
  );
}

export function ReviewPage({ versionId }: Readonly<{ versionId: string }>) {
  const proposal = useProposal(versionId);
  const navigate = useNavigate();
  const [dialog, setDialog] = useState<"approve" | "reject" | null>(null);
  if (proposal.isError)
    return isNotFound(proposal.error) ? (
      <NotFound
        back={{
          label: glossaryCopy.backLabel,
          crumb: glossaryCopy.title,
          to: "/glossary/terms",
        }}
      />
    ) : (
      <ProblemAlert
        problem={problemOf(proposal.error)}
        onRetry={() => void proposal.refetch()}
      />
    );
  if (proposal.data === undefined)
    return <Skeleton label={copy.loadingProposal} rows={4} />;
  const detail = proposal.data;
  const toQueue = () => {
    void navigate({ to: "/glossary/review" });
  };
  const reload = () => {
    void proposal.refetch();
  };
  return (
    <>
      <PageHeader
        title={copy.pageTitle(detail.proposal.name)}
        breadcrumbs={[
          { label: "Home", to: "/" },
          { label: glossaryCopy.title, to: "/glossary/terms" },
          { label: copy.title, to: "/glossary/review" },
        ]}
        badges={
          <>
            <ChangeBadge change={detail.computed_change} />
            <ProposalFlags flags={detail.flags} />
            <TermBadges state={detail.state} />
          </>
        }
        actions={
          <Actions
            detail={detail}
            onApprove={() => {
              setDialog("approve");
            }}
            onReject={() => {
              setDialog("reject");
            }}
          />
        }
      />
      <Notices detail={detail} />
      <div className={styles.body}>
        <div className={styles.cell}>
          {detail.base === null ? (
            <ProposedTermCard detail={detail} />
          ) : (
            <Card title={copy.changesCard}>
              <TermDiff
                from={detail.base}
                to={detail.proposal}
                fromLabel={detail.base.version}
                toLabel={detail.proposal.version}
                captionHidden
              />
            </Card>
          )}
        </div>
        <div className={styles.cell}>
          <ProposalCard detail={detail} />
          {detail.near_duplicates.length > 0 ? (
            <Card title={copy.similarCard}>
              <NearDuplicates items={detail.near_duplicates} bare />
            </Card>
          ) : null}
        </div>
      </div>
      {detail.can_approve ? (
        <ApproveDialog
          open={dialog === "approve"}
          onOpenChange={(open) => {
            setDialog(open ? "approve" : null);
          }}
          detail={detail}
          onApproved={toQueue}
          onReload={reload}
        />
      ) : null}
      {detail.can_reject ? (
        <RejectDialog
          open={dialog === "reject"}
          onOpenChange={(open) => {
            setDialog(open ? "reject" : null);
          }}
          detail={detail}
          onRejected={toQueue}
          onReload={reload}
        />
      ) : null}
    </>
  );
}

/** The decision buttons the hints allow; none once the proposal is decided. */
function Actions({
  detail,
  onApprove,
  onReject,
}: Readonly<{
  detail: GlossaryProposalDetail;
  onApprove: () => void;
  onReject: () => void;
}>) {
  const reasonId = useId();
  const flagged = detail.flags.own || detail.flags.classification_lowered;
  const blockedDowngrade =
    !detail.can_approve && detail.approve_blocked_reason === "downgrade";
  if (!detail.can_approve && !detail.can_reject && !blockedDowngrade)
    return null;
  return (
    <>
      {detail.can_reject ? (
        <Button
          variant="secondary"
          size="small"
          icon={CircleX}
          onClick={onReject}
        >
          {copy.reject}
        </Button>
      ) : null}
      {detail.can_approve ? (
        <Button
          variant="primary"
          size="small"
          icon={CircleCheck}
          onClick={onApprove}
        >
          {flagged ? copy.approveFlagged : copy.approve}
        </Button>
      ) : null}
      {blockedDowngrade ? (
        // Focusable, so the reason shows on focus as well as on hover; a click does nothing.
        <Tooltip content={copy.downgradeBlocked} side="bottom" align="end">
          <Button
            variant="primary"
            size="small"
            icon={CircleCheck}
            aria-disabled="true"
            aria-describedby={reasonId}
            onClick={(event) => {
              event.preventDefault();
            }}
          >
            {copy.approve}
          </Button>
        </Tooltip>
      ) : null}
      {blockedDowngrade ? (
        <VisuallyHidden id={reasonId}>{copy.downgradeBlocked}</VisuallyHidden>
      ) : null}
    </>
  );
}

/** The warnings and the decision, each only when it applies. */
function Notices({ detail }: Readonly<{ detail: GlossaryProposalDetail }>) {
  const pending = detail.state === "proposed";
  const decider = usePrincipalLabel(detail.decision?.by);
  const notices: ReactNode[] = [];
  if (pending && detail.can_approve && detail.flags.own)
    notices.push(
      <Alert key="own" intent="warning" title={copy.ownTitle}>
        {copy.ownBody}
      </Alert>,
    );
  if (pending && detail.approve_blocked_reason === "own")
    notices.push(
      <Alert key="own-blocked" intent="neutral">
        {copy.ownBlocked}
      </Alert>,
    );
  if (
    pending &&
    detail.flags.classification_lowered &&
    detail.approve_blocked_reason !== "own"
  )
    notices.push(
      <Alert key="downgrade" intent="warning" title={copy.downgradeTitle}>
        {`${downgradeText(detail)} ${copy.downgradeRule}`}
      </Alert>,
    );
  if (detail.decision !== null) {
    const decision = detail.decision;
    notices.push(
      <Alert key="decided" intent="info">
        <p>
          {copy.decided(
            detail.state === "rejected" ? "rejected" : "approved",
            decider,
            formatDay(decision.at),
          )}
        </p>
        {decision.reason ? (
          <p className={styles.reason}>
            {glossaryCopy.versions.reason(decision.reason)}
          </p>
        ) : null}
      </Alert>,
    );
  }
  if (notices.length === 0) return null;
  return <div className={overview.notices}>{notices}</div>;
}

function ProposalCard({
  detail,
}: Readonly<{ detail: GlossaryProposalDetail }>) {
  const scopeOf = useScopeLabel();
  return (
    <Card title={copy.proposalCard}>
      <Facts
        rows={[
          [
            copy.proposedBy,
            <PrincipalName key="by" id={detail.proposal.proposed_by} />,
          ],
          [copy.proposedOn, formatDay(detail.proposal.proposed_at)],
          [
            copy.scope,
            <Breakable key="scope" text={scopeOf(detail.folder_id)} />,
          ],
          [copy.computedChange, computedChangeText(detail)],
        ]}
      />
    </Card>
  );
}

/** A new term: the values the term page's Overview would show, in one card. */
function ProposedTermCard({
  detail,
}: Readonly<{ detail: GlossaryProposalDetail }>) {
  const version: GlossaryTermVersion = detail.proposal;
  const meaning =
    version.classification in CLASSIFICATION_MEANINGS
      ? CLASSIFICATION_MEANINGS[version.classification as Classification]
      : null;
  const rows: [string, ReactNode][] = [
    [terms.logicalType, version.logical_type],
  ];
  if (version.format) rows.push([terms.format, version.format]);
  if (version.allowed_values.length > 0)
    rows.push([
      terms.allowedValues,
      <Chips key="allowed" values={version.allowed_values} mono />,
    ]);
  if (version.unit) rows.push([terms.unit, version.unit]);
  rows.push(
    [
      terms.classification,
      <span key="classification" className={overview.classification}>
        <TermBadges classification={version.classification} />
        {meaning ? <span>{meaning}</span> : null}
      </span>,
    ],
    [terms.pii, version.pii ? terms.yes : terms.no],
    [terms.owner, <OwnerName key="owner" owner={version.owner} />],
  );
  return (
    <Card title={copy.proposedTermCard}>
      <div className={overview.cardStack}>
        <p className={overview.lead}>{version.meaning}</p>
        {version.synonyms.length > 0 ? (
          <Values label={terms.synonyms} values={version.synonyms} />
        ) : null}
        {version.examples.length > 0 ? (
          <Values label={terms.examples} values={version.examples} mono />
        ) : null}
        <Facts rows={rows} />
      </div>
    </Card>
  );
}
