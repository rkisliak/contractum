// Meaning chips on the contract version page (IMPC-04): one chip per bound column, "<term name>
// v<version>" with the term's state badge, linking to the term. A term the caller may not read
// (or one outside the contract's folder chain) shows a neutral "Meaning not available" chip with
// no link. Unbound columns get no row, and a version without bindings renders nothing.
import { Link } from "@tanstack/react-router";
import { Badge } from "@/components/Badge";
import { ProblemAlert } from "@/components/ProblemAlert";
import { problemOf } from "@/lib/unexpected";
import { useVersionMeanings, type ContractMeaning } from "./meaningApi";
import { meaningCopy } from "./meaningCopy";
import { TermBadges } from "./TermBadges";
import styles from "./MeaningChips.module.css";

const copy = meaningCopy.chips;

export function MeaningChip({
  meaning,
}: Readonly<{ meaning: ContractMeaning }>) {
  if (!meaning.available || meaning.name === null || meaning.version === null)
    return <Badge intent="neutral">{copy.unavailable}</Badge>;
  return (
    <span className={styles.chip}>
      <Link
        to="/glossary/terms/$termId"
        params={{ termId: meaning.term_id }}
        className={styles.link}
      >
        {copy.label(meaning.name, meaning.version)}
      </Link>
      <TermBadges state={meaning.state} />
    </span>
  );
}

export function MeaningChips({
  contractId,
  versionRef,
}: Readonly<{
  contractId: string;
  versionRef: string;
}>) {
  const meanings = useVersionMeanings(contractId, versionRef);
  if (meanings.error)
    return (
      <ProblemAlert
        problem={problemOf(meanings.error)}
        onRetry={() => void meanings.refetch()}
      />
    );
  const bindings = meanings.data?.bindings ?? [];
  if (bindings.length === 0) return null;
  return (
    <section className={styles.section} aria-label={copy.heading}>
      <h3 className={styles.heading}>{copy.heading}</h3>
      <dl className={styles.list}>
        {bindings.map((meaning) => (
          <div key={meaning.binding_pointer} className={styles.row}>
            <dt>{meaning.column ?? meaning.pointer}</dt>
            <dd>
              <MeaningChip meaning={meaning} />
            </dd>
          </div>
        ))}
      </dl>
    </section>
  );
}
