// The term page Overview, meaning first. At 1024px and up the main column holds Meaning and the
// ODCS column, the side column Technical spec, Governance and Related terms; on a phone the cards
// read Meaning, Technical spec, Governance, Related terms, ODCS column (the DOM order, so the
// reading and focus order match what a phone shows). The wide layout is two rows of two cells
// (Meaning beside Technical spec, the ODCS column beside Governance and Related terms), and the
// cells of a row share one height, so the cards side by side end level (the layout audit's R8). A field with no value is left out, never
// shown as "None": the Synonyms and Examples blocks, the Format, Allowed values and Unit rows, the
// Review by and Approved by rows and the whole Related terms card.
import { Link } from "@tanstack/react-router";
import type { ReactNode } from "react";
import type { GlossaryTerm, GlossaryTermVersion } from "@/api/types";
import { Badge } from "@/components/Badge";
import { StatusBadge } from "@/components/Badge/status";
import { Breakable } from "@/components/Breakable";
import { Card } from "@/components/Card";
import { PrincipalName } from "@/components/PrincipalName";
import { useFolderPathLabel } from "@/features/folders/FolderSelect";
import { cx } from "@/lib/cx";
import {
  CLASSIFICATION_MEANINGS,
  formatDay,
  glossaryCopy,
  type Classification,
} from "./copy";
import { useTerm } from "./api";
import { OdcsColumnPreview } from "./OdcsColumnPreview";
import { OwnerName } from "./owner";
import { TermBadges } from "./TermBadges";
import styles from "./TermPage.module.css";

const copy = glossaryCopy.overview;

/**
 * A folder as a term scope: Root reads "Company-wide", any other folder its path. A term's
 * `organization_id` of null also marks Root, so a reader whose folder list leaves Root out (a Team
 * member) still reads "Company-wide" rather than "Folder you cannot see".
 */
export function useScopeLabel(): (
  folderId: string,
  organizationId?: string | null,
) => string {
  const pathOf = useFolderPathLabel();
  return (folderId, organizationId) => {
    if (organizationId === null) return glossaryCopy.companyWide;
    const path = pathOf(folderId);
    return path === "Root" ? glossaryCopy.companyWide : path;
  };
}

/** The version the page describes: the approved one, else the proposal (for proposal readers). */
export function shownVersion(term: GlossaryTerm): GlossaryTermVersion | null {
  return term.current_version ?? term.proposal;
}

/** The Overview tab route: the term page frame shows the loading, error and not-found states. */
export function TermOverviewTab({ termId }: { termId: string }) {
  const term = useTerm(termId);
  return term.data ? <TermOverview term={term.data} /> : null;
}

export function TermOverview({ term }: Readonly<{ term: GlossaryTerm }>) {
  const version = shownVersion(term);
  // No readable version (a withdrawn or rejected term for a reader): the header says it all.
  if (version === null) return null;
  const related = term.related ?? [];
  return (
    <div className={styles.overview}>
      <div className={cx(styles.cell, styles.meaningCell)}>
        <MeaningCard version={version} />
      </div>
      <div className={cx(styles.cell, styles.specCell)}>
        <SpecCard version={version} />
      </div>
      <div className={cx(styles.cell, styles.governanceCell)}>
        <GovernanceCard term={term} version={version} />
        {related.length > 0 ? (
          <Card title={copy.relatedCard}>
            <ul className={styles.relatedList}>
              {related.map((item) => (
                <li key={item.id} className={styles.relatedItem}>
                  <Link
                    to="/glossary/terms/$termId"
                    params={{ termId: item.id }}
                    className={styles.link}
                  >
                    {item.name}
                  </Link>
                  {item.state === "approved" ? null : (
                    <TermBadges state={item.state} />
                  )}
                </li>
              ))}
            </ul>
          </Card>
        ) : null}
      </div>
      <div className={cx(styles.cell, styles.odcsCell)}>
        <Card title={copy.odcsCard}>
          <OdcsColumnPreview term={version} />
        </Card>
      </div>
    </div>
  );
}

function MeaningCard({ version }: Readonly<{ version: GlossaryTermVersion }>) {
  return (
    <Card title={copy.meaningCard}>
      <div className={styles.cardStack}>
        <p className={styles.lead}>{version.meaning}</p>
        {version.synonyms.length > 0 ? (
          <Values label={copy.synonyms} values={version.synonyms} />
        ) : null}
        {version.examples.length > 0 ? (
          <Values label={copy.examples} values={version.examples} mono />
        ) : null}
      </div>
    </Card>
  );
}

/** A labelled row of value chips (synonyms in the normal font, examples in monospace). */
export function Values({
  label,
  values,
  mono = false,
}: Readonly<{
  label: string;
  values: readonly string[];
  mono?: boolean;
}>) {
  return (
    <div className={styles.values}>
      <h3 className={styles.subLabel}>{label}</h3>
      <Chips values={values} mono={mono} />
    </div>
  );
}

export function Chips({
  values,
  mono = false,
}: Readonly<{
  values: readonly string[];
  mono?: boolean;
}>) {
  return (
    <ul className={styles.chips}>
      {values.map((value, index) => (
        <li key={`${String(index)}-${value}`}>
          <Badge intent="neutral" mono={mono}>
            {value}
          </Badge>
        </li>
      ))}
    </ul>
  );
}

/** Facts as a description list, each label above its value. */
export function Facts({ rows }: Readonly<{ rows: [string, ReactNode][] }>) {
  return (
    <dl className={styles.factList}>
      {rows.map(([label, value]) => (
        <div key={label} className={styles.factItem}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function SpecCard({ version }: Readonly<{ version: GlossaryTermVersion }>) {
  const rows: [string, ReactNode][] = [
    [copy.logicalType, version.logical_type],
  ];
  if (version.format) rows.push([copy.format, version.format]);
  if (version.allowed_values.length > 0)
    rows.push([
      copy.allowedValues,
      <Chips key="allowed" values={version.allowed_values} mono />,
    ]);
  if (version.unit) rows.push([copy.unit, version.unit]);
  return (
    <Card title={copy.specCard}>
      <Facts rows={rows} />
    </Card>
  );
}

function GovernanceCard({
  term,
  version,
}: Readonly<{
  term: GlossaryTerm;
  version: GlossaryTermVersion;
}>) {
  const scopeOf = useScopeLabel();
  const meaning =
    version.classification in CLASSIFICATION_MEANINGS
      ? CLASSIFICATION_MEANINGS[version.classification as Classification]
      : null;
  const rows: [string, ReactNode][] = [
    [
      copy.classification,
      <span key="classification" className={styles.classification}>
        <TermBadges classification={version.classification} />
        {meaning ? <span>{meaning}</span> : null}
      </span>,
    ],
    [copy.pii, version.pii ? copy.yes : copy.no],
    [copy.owner, <OwnerName key="owner" owner={version.owner} />],
    [
      copy.scope,
      <Breakable
        key="scope"
        text={scopeOf(term.folder_id, term.organization_id)}
      />,
    ],
  ];
  if (term.review_by) rows.push([copy.reviewBy, formatDay(term.review_by)]);
  // Only an approved version has an approver; a proposal shown to its readers has none yet.
  const approved = term.current_version;
  if (approved?.decided_by)
    rows.push([
      copy.approvedBy,
      <span key="approved" className={styles.approvedBy}>
        <span>
          <PrincipalName id={approved.decided_by} />
          {approved.decided_at ? `, ${formatDay(approved.decided_at)}` : null}
        </span>
        {approved.self_approved ? <StatusBadge status="self-approved" /> : null}
      </span>,
    ]);
  return (
    <Card title={copy.governanceCard}>
      <Facts rows={rows} />
    </Card>
  );
}
