// /glossary/candidates/$candidateId: one candidate term for stewards. The header names the label
// and the state; "About this candidate" lists the inferred type, the Organization and the matching
// keys; "Evidence" lists the columns behind the candidate as the API trimmed them (only columns of
// contracts and uploads the caller may read, up to 50): the column with its description, the type,
// the source (a link to the contract's Latest version, or the uploaded table's name) and the
// folder. A hidden or unknown candidate is the one NotFound page. Every name and description
// renders as plain text.
import { Link } from "@tanstack/react-router";
import type { ReactNode } from "react";
import type { GlossaryCandidateEvidence } from "@/api/types";
import { Breakable } from "@/components/Breakable";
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
import { CandidateStateBadge } from "./CandidatesPage";
import { glossaryCopy } from "./copy";
import { Chips, Facts, useScopeLabel } from "./TermOverview";
import styles from "./Candidates.module.css";

const copy = glossaryCopy.candidates;

/** The evidence row's type: the logical type, then the physical one in brackets when both. */
export function evidenceType(row: GlossaryCandidateEvidence): string {
  if (row.logical_type && row.physical_type)
    return `${row.logical_type} (${row.physical_type})`;
  return row.logical_type ?? row.physical_type ?? copy.noType;
}

function SourceCell({ row }: { row: GlossaryCandidateEvidence }) {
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

export function CandidatePage({ candidateId }: { candidateId: string }) {
  const candidate = useCandidate(candidateId);
  const scopeOf = useScopeLabel();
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

  const facts: [string, ReactNode][] = [
    [copy.inferredType, detail.logical_type ?? copy.noType],
    [
      copy.scope,
      <Breakable key="scope" text={scopeOf(detail.partition_folder_id)} />,
    ],
  ];
  if (detail.sample_keys.length > 0)
    facts.push([copy.keys, <Chips key="keys" values={detail.sample_keys} />]);

  const columns: Column<GlossaryCandidateEvidence>[] = [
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
      />
      <div className={styles.body}>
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
