// Glossary updates for contract editors (IMPC-05): bound terms that moved to a newer major version
// or were deprecated. The contract page shows a notice to holders of contract:update at the
// contract's folder (others see nothing, never an error); Home shows a "Glossary updates" card
// for the contracts in the caller's edit scope, with Load more and no count. Term names the
// caller may not read come back as null and read "A term you cannot see".
import { Link } from "@tanstack/react-router";
import { Alert } from "@/components/Alert";
import { Button } from "@/components/Button";
import { Card } from "@/components/Card";
import { ProblemAlert } from "@/components/ProblemAlert";
import { useCapabilities } from "@/features/access/useCapabilities";
import gov from "@/features/governance/gov.module.css";
import { problemOf } from "@/lib/unexpected";
import {
  useContractGlossaryUpdates,
  useHomeGlossaryUpdates,
  type GlossaryUpdate,
} from "./meaningApi";
import { meaningCopy } from "./meaningCopy";
import chips from "./MeaningChips.module.css";
import styles from "./GlossaryHomeTasks.module.css";

const copy = meaningCopy.updates;

/** "Customer ID: bound to v1, now v2" or "Customer ID: bound to v1, deprecated". */
export function updateLine(update: GlossaryUpdate): string {
  const name = update.name ?? copy.unnamed;
  if (update.state === "deprecated" || update.current_major === null)
    return copy.deprecated(name, update.pinned_major);
  return copy.newerMajor(name, update.pinned_major, update.current_major);
}

function UpdateList({ updates }: Readonly<{ updates: GlossaryUpdate[] }>) {
  return (
    <ul className={chips.updates}>
      {updates.map((update) => (
        <li key={`${update.term_id}-${String(update.pinned_major)}`}>
          {update.name === null ? (
            updateLine(update)
          ) : (
            <Link
              to="/glossary/terms/$termId"
              params={{ termId: update.term_id }}
              className={chips.link}
            >
              {updateLine(update)}
            </Link>
          )}
        </li>
      ))}
    </ul>
  );
}

/** The notice on the contract page; hidden without contract:update or when nothing moved on. */
export function GlossaryUpdatesNotice({
  contractId,
  folderId,
}: Readonly<{
  contractId: string;
  folderId: string;
}>) {
  const caps = useCapabilities(folderId);
  const allowed = !caps.isPending && caps.can("contract:update");
  const updates = useContractGlossaryUpdates(contractId, allowed);
  if (!allowed || updates.error || !updates.data) return null;
  if (updates.data.updates.length === 0) return null;
  return (
    <Alert intent="info" title={copy.title}>
      <p>{copy.intro}</p>
      <UpdateList updates={updates.data.updates} />
    </Alert>
  );
}

/** Home's card: rendered by the caller only when a contract in its edit scope has an update. */
export function GlossaryUpdatesCard({
  list,
}: Readonly<{
  list: ReturnType<typeof useHomeGlossaryUpdates>;
}>) {
  if (list.error)
    return (
      <Card header="band" title={copy.title}>
        <ProblemAlert problem={problemOf(list.error)} onRetry={list.refetch} />
      </Card>
    );
  if (list.rows.length === 0) return null;
  return (
    <Card
      header="band"
      title={copy.title}
      footer={
        list.hasMore ? (
          <Button
            variant="ghost"
            size="small"
            busy={list.isLoadingMore}
            busyLabel={copy.loadingMore}
            onClick={list.loadMore}
          >
            {copy.loadMore}
          </Button>
        ) : undefined
      }
    >
      <div className={styles.cardBody}>
        {list.pageError ? (
          <ProblemAlert problem={problemOf(list.pageError)} context="action" />
        ) : null}
        <ul className={styles.rows}>
          {list.rows.map((item) => (
            <li key={item.contract_id} className={styles.row}>
              <span className={styles.rowMain}>
                <Link
                  to="/contracts/$contractId"
                  params={{ contractId: item.contract_id }}
                  className={gov.rowLink}
                >
                  {item.name ?? item.odcs_id}
                </Link>
                <UpdateList updates={item.updates} />
              </span>
            </li>
          ))}
        </ul>
      </div>
    </Card>
  );
}
