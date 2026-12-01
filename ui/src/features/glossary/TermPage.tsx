// /glossary/terms/$termId: the term page, meaning first. The header names the term under
// Home > Glossary, and the meaning reads as a Lead paragraph. A hidden or unknown term is the one
// NotFound page, so the page never tells whether a term exists. Term text renders as plain text.
import { Card } from "@/components/Card";
import { NotFound } from "@/components/NotFound";
import { PageHeader } from "@/components/PageHeader";
import { ProblemAlert } from "@/components/ProblemAlert";
import { Skeleton } from "@/components/states";
import { isNotFound, problemOf } from "@/lib/unexpected";
import { useTerm } from "./api";
import { glossaryCopy } from "./copy";
import gov from "@/features/governance/gov.module.css";
import styles from "./glossary.module.css";

export function TermPage({ termId }: { termId: string }) {
  const term = useTerm(termId);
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
  // The approved version, else the pending proposal (only callers who read proposals get one).
  const shown = data.current_version ?? data.proposal;
  return (
    <>
      <PageHeader
        title={data.name}
        breadcrumbs={[
          { label: "Home", to: "/" },
          { label: glossaryCopy.title, to: "/glossary/terms" },
        ]}
      />
      {shown ? (
        <div className={gov.stack}>
          <Card title={glossaryCopy.meaningCard}>
            <p className={styles.lead}>{shown.meaning}</p>
          </Card>
        </div>
      ) : null}
    </>
  );
}
