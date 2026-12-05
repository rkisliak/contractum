// /glossary/terms/$termId: the term page frame around its tabs (Overview, Versions, Where used,
// History). The header names the term under Home > Glossary with its badges (state, version, classification,
// PII, Review overdue) and one fact row "Owner {name} · {Scope} · Review by {date}". Notices sit
// above the tabs only when they apply: a waiting change (its "Open proposal" goes to the review
// page for an approver, else to the Versions comparison), an overdue review, a deprecated term.
// "Propose change" opens the term form for an approved term, for proposers in its folder; "More
// actions" holds Confirm still valid, Copy term link, Withdraw proposal and Deprecate term for the
// callers who may use them (TermActions). The overdue notice offers "Confirm still valid" too.
// History is a tab only for holders of glossary:read in the term's folder (the API answers no one
// else). A hidden or unknown term is the one NotFound page, so the page never tells whether a term
// exists. Term text renders as plain text.
import { Plus } from "lucide-react";
import { useState, type ReactNode } from "react";
import type { GlossaryTerm } from "@/api/types";
import { Alert } from "@/components/Alert";
import { Button, ButtonLink } from "@/components/Button";
import { NotFound } from "@/components/NotFound";
import { PageHeader } from "@/components/PageHeader";
import { usePrincipalLabel } from "@/components/PrincipalName";
import { ProblemAlert } from "@/components/ProblemAlert";
import { Skeleton } from "@/components/states";
import { TabNav } from "@/components/Tabs";
import { useCapabilities } from "@/features/access/useCapabilities";
import { useMe } from "@/features/access/useMe";
import { useFolderList } from "@/features/folders/api";
import { isNotFound, problemOf } from "@/lib/unexpected";
import { useTerm } from "./api";
import { ConfirmValidDialog } from "./ConfirmValidDialog";
import { formatDay, glossaryCopy, todayIso } from "./copy";
import { useOwnerLabel } from "./owner";
import { ownsTerm, TermActions } from "./TermActions";
import { TermBadges } from "./TermBadges";
import { shownVersion, useScopeLabel } from "./TermOverview";
import { meaningCopy } from "./meaningCopy";
import styles from "./TermPage.module.css";

const copy = glossaryCopy.term;

/** A review date before today (UTC) is overdue, the rule the terms list uses. */
export function isOverdue(reviewBy: string | null, today = todayIso()) {
  return reviewBy !== null && reviewBy < today;
}

/**
 * The caller's capabilities in the term's folder, asked only when the caller can see that folder.
 * A term from a folder above the caller's own (readable through approved terms) sits in a folder
 * the capability check answers 404 for, and no role there gives the caller glossary:read: every
 * role that holds it also reads the folder.
 */
export function useTermFolderCapabilities(folderId: string | undefined) {
  const folders = useFolderList();
  const visible =
    folderId !== undefined &&
    (folders.data?.folders.some((folder) => folder.id === folderId) ?? false);
  const caps = useCapabilities(visible ? folderId : null, { enabled: visible });
  return {
    can: (permission: string) => visible && caps.can(permission),
    isPending:
      folderId === undefined ||
      folders.isPending ||
      (visible && caps.isPending),
  };
}

export function TermPage({
  termId,
  children,
}: Readonly<{
  termId: string;
  children?: ReactNode;
}>) {
  const term = useTerm(termId);
  const caps = useTermFolderCapabilities(term.data?.folder_id);
  const me = useMe();
  // The stable link the clipboard refused, shown for copying by hand.
  const [linkToCopy, setLinkToCopy] = useState<string | null>(null);
  if (term.isError)
    return isNotFound(term.error) ? (
      <NotFound
        back={{
          label: glossaryCopy.backLabel,
          crumb: glossaryCopy.title,
          to: "/glossary/terms",
        }}
      />
    ) : (
      <ProblemAlert
        problem={problemOf(term.error)}
        onRetry={() => void term.refetch()}
      />
    );
  if (term.data === undefined)
    return <Skeleton label={glossaryCopy.loadingTerm} rows={4} />;
  const data = term.data;
  const version = shownVersion(data);
  const overdue = isOverdue(data.review_by);
  const base = `/glossary/terms/${data.id}`;
  const tabs = [
    { to: base, label: copy.overviewTab, exact: true },
    { to: `${base}/versions`, label: copy.versionsTab },
    { to: `${base}/usage`, label: meaningCopy.usage.tab },
    ...(caps.can("glossary:read")
      ? [{ to: `${base}/history`, label: copy.historyTab }]
      : []),
  ];
  return (
    <>
      <PageHeader
        title={data.name}
        breadcrumbs={[
          { label: "Home", to: "/" },
          { label: glossaryCopy.title, to: "/glossary/terms" },
        ]}
        badges={
          <TermBadges
            state={data.state}
            version={version?.version}
            classification={version?.classification}
            pii={version?.pii}
            overdue={overdue}
          />
        }
        description={<FactRow term={data} />}
        actions={
          <>
            {data.state === "approved" && caps.can("glossary:propose") ? (
              <ButtonLink
                variant="primary"
                size="small"
                icon={Plus}
                to="/glossary/terms/$termId/edit"
                params={{ termId: data.id }}
              >
                {glossaryCopy.form.proposeChange}
              </ButtonLink>
            ) : null}
            <TermActions
              term={data}
              can={caps.can}
              onCopyFailed={setLinkToCopy}
            />
          </>
        }
      />
      <Notices
        term={data}
        overdue={overdue}
        canApprove={caps.can("glossary:approve")}
        canConfirm={
          ownsTerm(me.data, version?.owner) || caps.can("glossary:approve")
        }
        linkToCopy={linkToCopy}
        onLinkShown={() => {
          setLinkToCopy(null);
        }}
      />
      <TabNav label={copy.tabsLabel} items={tabs} />
      {children}
    </>
  );
}

function FactRow({ term }: Readonly<{ term: GlossaryTerm }>) {
  const version = shownVersion(term);
  const owner = useOwnerLabel(version?.owner);
  const scopeOf = useScopeLabel();
  const facts = [
    ...(version ? [copy.ownerFact(owner)] : []),
    scopeOf(term.folder_id, term.organization_id),
    ...(term.review_by ? [copy.reviewByFact(formatDay(term.review_by))] : []),
  ];
  return (
    <p className={styles.facts}>
      {facts.map((fact, index) => (
        <span key={`${String(index)}-${fact}`} className={styles.fact}>
          {fact}
          {/* The dot ends a fact, so a wrapped row never starts with one. */}
          {index < facts.length - 1 ? (
            <span className={styles.separator} aria-hidden="true">
              ·
            </span>
          ) : null}
        </span>
      ))}
    </p>
  );
}

function Notices({
  term,
  overdue,
  canApprove,
  canConfirm,
  linkToCopy,
  onLinkShown,
}: Readonly<{
  term: GlossaryTerm;
  overdue: boolean;
  canApprove: boolean;
  /** The caller may confirm the term still valid (owner, data steward, Global admin). */
  canConfirm: boolean;
  linkToCopy: string | null;
  onLinkShown: () => void;
}>) {
  const [confirming, setConfirming] = useState(false);
  const pending = term.pending_proposal ?? null;
  // A waiting change to an approved term; a new term's own proposal is its Proposed state.
  const change = pending !== null && term.current_version !== null;
  const showOverdue = overdue && term.state === "approved";
  const deprecated = term.state === "deprecated";
  if (!change && !showOverdue && !deprecated && linkToCopy === null)
    return null;
  return (
    <div className={styles.notices}>
      {linkToCopy !== null ? (
        <Alert
          intent="warning"
          title={glossaryCopy.actions.copyFailedTitle}
          onDismiss={onLinkShown}
        >
          <p className={styles.copyLink}>{linkToCopy}</p>
        </Alert>
      ) : null}
      {change ? <PendingNotice term={term} canApprove={canApprove} /> : null}
      {showOverdue && term.review_by ? (
        <Alert
          intent="warning"
          title={copy.overdueTitle(formatDay(term.review_by))}
          action={
            canConfirm ? (
              <Button
                variant="outline-neutral"
                size="small"
                onClick={() => {
                  setConfirming(true);
                }}
              >
                {glossaryCopy.confirm.action}
              </Button>
            ) : undefined
          }
        >
          {copy.overdueBody}
        </Alert>
      ) : null}
      {canConfirm && showOverdue ? (
        <ConfirmValidDialog
          open={confirming}
          onOpenChange={setConfirming}
          termId={term.id}
          name={term.name}
        />
      ) : null}
      {deprecated ? (
        <Alert intent="neutral" title={copy.deprecatedTitle}>
          {copy.deprecatedBody}
        </Alert>
      ) : null}
    </div>
  );
}

function PendingNotice({
  term,
  canApprove,
}: Readonly<{
  term: GlossaryTerm;
  canApprove: boolean;
}>) {
  const pending = term.pending_proposal;
  const proposer = usePrincipalLabel(pending?.proposed_by);
  if (!pending) return null;
  return (
    <Alert
      intent="info"
      title={copy.pendingTitle}
      action={
        canApprove ? (
          // An approver reviews it on its review page.
          <ButtonLink
            variant="outline-neutral"
            size="small"
            to="/glossary/review/$versionId"
            params={{ versionId: pending.version_id }}
          >
            {copy.openProposal}
          </ButtonLink>
        ) : (
          // Everyone else reads it against the approved version, field by field, in Versions.
          <ButtonLink
            variant="outline-neutral"
            size="small"
            to="/glossary/terms/$termId/versions"
            params={{ termId: term.id }}
            search={{ from: term.current_version?.id, to: pending.version_id }}
          >
            {copy.openProposal}
          </ButtonLink>
        )
      }
    >
      {copy.pendingBody(
        pending.version,
        proposer,
        formatDay(pending.proposed_at),
      )}
    </Alert>
  );
}
