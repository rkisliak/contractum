// The impact preview in the Approve dialog (IMPC-02): the Latest contracts the approver may read
// that this proposal would affect, loaded when the dialog opens. A breaking change lists the
// columns bound to the major it replaces; new names or synonyms list the unbound columns that
// would newly match. Both lists page with "Show more" and never print a count. The preview only
// informs: Approve stays usable while it loads or fails, and the API decides.
import { Button } from "@/components/Button";
import { ProblemAlert } from "@/components/ProblemAlert";
import { Skeleton } from "@/components/states";
import { problemOf } from "@/lib/unexpected";
import {
  useProposalImpact,
  type ImpactContract,
  type ImpactRow,
} from "./meaningApi";
import { meaningCopy } from "./meaningCopy";
import styles from "./ImpactPreview.module.css";

const copy = meaningCopy.impact;

function columnNames(contract: ImpactContract): string[] {
  return contract.columns.map(
    (column) => column.column ?? column.key ?? column.pointer,
  );
}

function ImpactList({
  label,
  help,
  rows,
}: Readonly<{
  label: string;
  help: string;
  rows: ImpactRow[];
}>) {
  if (rows.length === 0) return null;
  return (
    <div className={styles.group}>
      <p className={styles.label}>{label}</p>
      <p className={styles.help}>{help}</p>
      <ul className={styles.list} aria-label={label}>
        {rows.map(({ contract }) => (
          <li key={contract.version_id}>
            {contract.name ?? contract.odcs_id}
            {contract.semver ? ` ${contract.semver}` : ""}
            <span className={styles.columns}>
              {" · "}
              {copy.columns(columnNames(contract))}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function ImpactPreview({
  versionId,
  open,
}: Readonly<{
  versionId: string;
  open: boolean;
}>) {
  const impact = useProposalImpact(versionId, open);
  const bound = impact.rows.filter((row) => row.kind === "bound");
  const matches = impact.rows.filter((row) => row.kind === "new_matches");
  return (
    <section className={styles.preview} aria-label={copy.heading}>
      <h3 className={styles.heading}>{copy.heading}</h3>
      {impact.error ? (
        <ProblemAlert
          problem={problemOf(impact.error)}
          onRetry={impact.refetch}
        />
      ) : impact.isPending ? (
        <Skeleton label={copy.loading} rows={2} />
      ) : (
        <>
          <ImpactList label={copy.bound} help={copy.boundHelp} rows={bound} />
          <ImpactList
            label={copy.newMatches}
            help={copy.newMatchesHelp}
            rows={matches}
          />
          {impact.rows.length === 0 && !impact.hasMore ? (
            <p className={styles.empty}>{copy.empty}</p>
          ) : null}
          {impact.pageError ? (
            <ProblemAlert problem={problemOf(impact.pageError)} />
          ) : null}
          {impact.hasMore ? (
            <div>
              <Button
                variant="ghost"
                size="small"
                busy={impact.isLoadingMore}
                busyLabel={copy.showingMore}
                onClick={impact.loadMore}
              >
                {copy.showMore}
              </Button>
            </div>
          ) : null}
        </>
      )}
    </section>
  );
}
