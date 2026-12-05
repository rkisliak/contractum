// /glossary/candidates/$candidateId: one candidate term for stewards. The header names the label
// and the state; "About this candidate" lists the inferred type, the Organization and the matching
// keys; "Evidence" lists the columns behind the candidate as the API trimmed them (only columns of
// contracts and uploads the caller may read, up to 50): the column with its description, the type,
// the source (a link to the contract's Latest version, or the uploaded table's name) and the
// folder. A hidden or unknown candidate is the one NotFound page. Every name and description
// renders as plain text.
//
// The steward's decisions on an open candidate: the Meaning card ("Fix meaning"), and "Promote…",
// "Merge into…" and "Dismiss" in the header. They need `can_act` (the server's answer: the caller curates the
// candidate's Organization); without it they are disabled with one short reason. A closed
// candidate shows no actions, and a note says why (with a link to the promoted term). The API
// decides every write again.
import { Link, useNavigate } from "@tanstack/react-router";
import { useId, useState, type ReactNode } from "react";
import type { GlossaryCandidate, GlossaryCandidateEvidence } from "@/api/types";
import { Breakable } from "@/components/Breakable";
import { Button } from "@/components/Button";
import { Card } from "@/components/Card";
import { DataTable, type Column } from "@/components/DataTable";
import { NotFound } from "@/components/NotFound";
import { PageHeader } from "@/components/PageHeader";
import { ProblemAlert } from "@/components/ProblemAlert";
import { Skeleton } from "@/components/states";
import { VisuallyHidden } from "@/components/VisuallyHidden";
import gov from "@/features/governance/gov.module.css";
import { isNotFound, problemOf } from "@/lib/unexpected";
import { useCandidate } from "./api";
import { CandidateMeaningForm } from "./CandidateMeaningForm";
import { CandidateStateBadge } from "./CandidatesPage";
import { glossaryCopy } from "./copy";
import { DismissCandidateDialog } from "./DismissCandidateDialog";
import { MergeCandidateDialog } from "./MergeCandidateDialog";
import { PromoteCandidateDialog } from "./PromoteCandidateDialog";
import { Chips, Facts, useScopeLabel } from "./TermOverview";
import styles from "./Candidates.module.css";

const copy = glossaryCopy.candidates;
const actionCopy = glossaryCopy.candidateActions;

type CandidateDialog = "promote" | "merge" | "dismiss" | null;

/** Why a closed candidate shows no actions, with a link to where it went when there is one. */
function ClosedNote({ detail }: Readonly<{ detail: GlossaryCandidate }>) {
  if (detail.state === "open") return null;
  return (
    <p className={styles.note}>
      {actionCopy.closed[detail.state]}{" "}
      {detail.state === "promoted" && detail.term_id !== null ? (
        <Link
          to="/glossary/terms/$termId"
          params={{ termId: detail.term_id }}
          className={gov.rowLink}
        >
          {actionCopy.openPromotedTerm}
        </Link>
      ) : null}
      {detail.state === "merged" && detail.merged_into_id !== null ? (
        <Link
          to="/glossary/candidates/$candidateId"
          params={{ candidateId: detail.merged_into_id }}
          className={gov.rowLink}
        >
          {actionCopy.openMergeTarget}
        </Link>
      ) : null}
    </p>
  );
}

/** The evidence row's type: the logical type, then the physical one in brackets when both. */
export function evidenceType(row: GlossaryCandidateEvidence): string {
  if (row.logical_type && row.physical_type)
    return `${row.logical_type} (${row.physical_type})`;
  return row.logical_type ?? row.physical_type ?? copy.noType;
}

function SourceCell({ row }: Readonly<{ row: GlossaryCandidateEvidence }>) {
  if (row.source === "contract" && row.contract_id !== null)
    return (
      <Link
        to="/contracts/$contractId/versions/$ref"
        params={{ contractId: row.contract_id, ref: "latest" }}
        className={gov.rowLink}
      >
        {copy.openContract}
        <VisuallyHidden>{copy.openContractFor(row.column_name)}</VisuallyHidden>
      </Link>
    );
  if (row.source === "upload" && row.table_name !== null)
    return <span className={styles.wrap}>{copy.table(row.table_name)}</span>;
  return row.source === "contract" ? copy.fromContract : copy.fromUpload;
}

function evidenceColumns(
  scopeOf: ReturnType<typeof useScopeLabel>,
): Column<GlossaryCandidateEvidence>[] {
  return [
    {
      id: "column",
      header: copy.column,
      rowHeader: true,
      cell: (row) => (
        <div className={styles.columnCell}>
          <span className={styles.columnName}>{row.column_name}</span>
          {row.description ? (
            <p className={styles.description}>{row.description}</p>
          ) : null}
        </div>
      ),
    },
    {
      id: "type",
      header: copy.type,
      cell: (row) => <span className={styles.wrap}>{evidenceType(row)}</span>,
    },
    {
      id: "source",
      header: copy.source,
      cell: (row) => <SourceCell row={row} />,
    },
    {
      id: "folder",
      header: copy.folder,
      hideBelow: 768,
      cell: (row) => <Breakable text={scopeOf(row.folder_id)} />,
    },
  ];
}

export function CandidatePage({
  candidateId,
}: Readonly<{ candidateId: string }>) {
  const candidate = useCandidate(candidateId);
  const scopeOf = useScopeLabel();
  const navigate = useNavigate();
  const reasonId = useId();
  const [dialog, setDialog] = useState<CandidateDialog>(null);
  if (candidate.isError)
    return isNotFound(candidate.error) ? (
      <NotFound
        back={{
          label: copy.backLabel,
          crumb: copy.navLabel,
          to: "/glossary/candidates",
        }}
      />
    ) : (
      <ProblemAlert
        problem={problemOf(candidate.error)}
        onRetry={() => void candidate.refetch()}
      />
    );
  if (candidate.data === undefined)
    return <Skeleton label={copy.loadingCandidate} rows={4} />;
  const detail = candidate.data;
  const open = detail.state === "open";
  const canAct = open && detail.can_act;
  const describedBy = canAct ? undefined : reasonId;

  const facts: [string, ReactNode][] = [
    [copy.inferredType, detail.logical_type ?? copy.noType],
    [
      copy.scope,
      <Breakable key="scope" text={scopeOf(detail.partition_folder_id)} />,
    ],
  ];
  if (detail.sample_keys.length > 0)
    facts.push([copy.keys, <Chips key="keys" values={detail.sample_keys} />]);

  const columns = evidenceColumns(scopeOf);

  return (
    <>
      <PageHeader
        title={detail.label}
        breadcrumbs={[
          { label: "Home", to: "/" },
          { label: glossaryCopy.title, to: "/glossary/terms" },
          { label: copy.navLabel, to: "/glossary/candidates" },
        ]}
        badges={<CandidateStateBadge state={detail.state} />}
        actions={
          open ? (
            <fieldset
              aria-label={actionCopy.actionsLabel}
              className={styles.actions}
            >
              <Button
                variant="primary"
                size="small"
                disabled={!canAct}
                aria-describedby={describedBy}
                onClick={() => {
                  setDialog("promote");
                }}
              >
                {actionCopy.promote}
              </Button>
              <Button
                variant="secondary"
                size="small"
                disabled={!canAct}
                aria-describedby={describedBy}
                onClick={() => {
                  setDialog("merge");
                }}
              >
                {actionCopy.merge}
              </Button>
              <Button
                variant="secondary"
                size="small"
                disabled={!canAct}
                aria-describedby={describedBy}
                onClick={() => {
                  setDialog("dismiss");
                }}
              >
                {actionCopy.dismiss}
              </Button>
            </fieldset>
          ) : null
        }
      />
      {canAct ? (
        <>
          <PromoteCandidateDialog
            open={dialog === "promote"}
            onOpenChange={(next) => {
              setDialog(next ? "promote" : null);
            }}
            detail={detail}
          />
          <MergeCandidateDialog
            open={dialog === "merge"}
            onOpenChange={(next) => {
              setDialog(next ? "merge" : null);
            }}
            detail={detail}
          />
          <DismissCandidateDialog
            open={dialog === "dismiss"}
            onOpenChange={(next) => {
              setDialog(next ? "dismiss" : null);
            }}
            detail={detail}
            onDismissed={() => {
              void navigate({ to: "/glossary/candidates" });
            }}
          />
        </>
      ) : null}
      <div className={styles.body}>
        {open && !detail.can_act ? (
          <p id={reasonId} className={styles.note}>
            {actionCopy.noAuthority}
          </p>
        ) : null}
        <ClosedNote detail={detail} />
        <CandidateMeaningForm
          key={detail.id}
          detail={detail}
          canEdit={canAct}
          {...(describedBy === undefined
            ? {}
            : { disabledReasonId: describedBy })}
        />
        <Card title={copy.factsCard}>
          <Facts rows={facts} />
        </Card>
        <Card title={copy.evidenceCard}>
          <div className={styles.stack}>
            <p className={styles.note}>{copy.evidenceNote}</p>
            {detail.evidence.length === 0 ? (
              <p className={styles.note}>{copy.noEvidence}</p>
            ) : (
              <DataTable
                caption={copy.evidenceCaption}
                captionHidden
                columns={columns}
                // Two uploads may hold the same table and column: the position is the row key.
                rows={detail.evidence.map((row, index) => ({
                  ...row,
                  key: String(index),
                }))}
                getRowId={(row) => row.key}
              />
            )}
          </div>
        </Card>
      </div>
    </>
  );
}
