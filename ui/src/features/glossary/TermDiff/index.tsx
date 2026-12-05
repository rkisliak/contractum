// TermDiff: what changed between two versions of a term, field by field. Only changed fields are
// listed, in the order of the term form. A list field (synonyms, examples, allowed values, related
// terms) shows each value, and a value only one side has carries the word "Added" or "Removed",
// never colour alone. The meaning shows both texts in full. At 768px and up it is a table
// "Field | {from} | {to}"; below, each field is a block with "Before" and "After". Values render
// as text. The review page reuses it inside its Changes card, with the caption for screen readers
// only.
import type { ReactNode } from "react";
import type { GlossaryTermVersion } from "@/api/types";
import { Badge } from "@/components/Badge";
import { StatusBadge } from "@/components/Badge/status";
import { DataTable, type Column } from "@/components/DataTable";
import { VisuallyHidden } from "@/components/VisuallyHidden";
import { isNotFound } from "@/lib/unexpected";
import { useTerm } from "../api";
import { glossaryCopy, termFieldLabel, TERM_FIELD_LABELS } from "../copy";
import { OwnerName } from "../owner";
import { TermBadges } from "../TermBadges";
import styles from "./TermDiff.module.css";

const copy = glossaryCopy.diff;

/** The content a diff compares: any term version (a version answer or a versions list row). */
export type DiffVersion = Pick<
  GlossaryTermVersion,
  | "name"
  | "meaning"
  | "synonyms"
  | "examples"
  | "logical_type"
  | "format"
  | "allowed_values"
  | "unit"
  | "classification"
  | "pii"
  | "owner"
  | "related_term_ids"
>;

const LIST_FIELDS = [
  "synonyms",
  "examples",
  "allowed_values",
  "related_term_ids",
] as const;
type ListField = (typeof LIST_FIELDS)[number];
export type DiffField = keyof typeof TERM_FIELD_LABELS;

/** The fields in form order (Meaning, Technical spec, Governance). */
const FIELD_ORDER = Object.keys(TERM_FIELD_LABELS) as DiffField[];

function isListField(field: DiffField): field is ListField {
  return (LIST_FIELDS as readonly string[]).includes(field);
}

function sameList(a: readonly string[], b: readonly string[]): boolean {
  const left = new Set(a);
  const right = new Set(b);
  return (
    left.size === right.size && [...left].every((value) => right.has(value))
  );
}

/** The fields whose value differs between two versions, in form order. Lists compare as sets. */
export function changedFields(from: DiffVersion, to: DiffVersion): DiffField[] {
  return FIELD_ORDER.filter((field) => {
    if (field === "owner")
      return from.owner.type !== to.owner.type || from.owner.id !== to.owner.id;
    if (isListField(field)) return !sameList(from[field], to[field]);
    return from[field] !== to[field];
  });
}

/** One side of a list field: each value, marked when the other side lacks it. */
function ListSide({
  values,
  other,
  mark,
  field,
  names,
}: Readonly<{
  values: readonly string[];
  other: readonly string[];
  mark: "diff-added" | "diff-removed";
  field: ListField;
  names: ReadonlyMap<string, string>;
}>) {
  if (values.length === 0)
    return <span className={styles.notSet}>{copy.notSet}</span>;
  const mono = field === "examples" || field === "allowed_values";
  return (
    <ul className={styles.list}>
      {values.map((value, index) => (
        <li key={`${String(index)}-${value}`} className={styles.listItem}>
          {field === "related_term_ids" ? (
            <RelatedName id={value} names={names} />
          ) : (
            <Badge intent="neutral" mono={mono}>
              {value}
            </Badge>
          )}
          {other.includes(value) ? null : <StatusBadge status={mark} />}
        </li>
      ))}
    </ul>
  );
}

/** A related term by name: from the names the page already has, else its own (visible) answer. */
function RelatedName({
  id,
  names,
}: {
  id: string;
  names: ReadonlyMap<string, string>;
}) {
  const known = names.get(id);
  return known === undefined ? <FetchedName id={id} /> : <span>{known}</span>;
}

function FetchedName({ id }: Readonly<{ id: string }>) {
  const term = useTerm(id);
  if (term.data) return <span>{term.data.name}</span>;
  if (term.isError && isNotFound(term.error))
    return <span className={styles.notSet}>{copy.relatedHidden}</span>;
  return <span className={styles.notSet}>…</span>;
}

function Value({
  field,
  version,
  other,
  side,
  names,
}: Readonly<{
  field: DiffField;
  version: DiffVersion;
  other: DiffVersion;
  side: "before" | "after";
  names: ReadonlyMap<string, string>;
}>): ReactNode {
  if (isListField(field))
    return (
      <ListSide
        values={version[field]}
        other={other[field]}
        mark={side === "before" ? "diff-removed" : "diff-added"}
        field={field}
        names={names}
      />
    );
  switch (field) {
    case "owner":
      return <OwnerName owner={version.owner} />;
    case "pii":
      return version.pii ? glossaryCopy.overview.yes : glossaryCopy.overview.no;
    case "classification":
      return <TermBadges classification={version.classification} />;
    case "meaning":
      return <p className={styles.text}>{version.meaning}</p>;
    default: {
      const value = version[field];
      return value === null || value === "" ? (
        <span className={styles.notSet}>{copy.notSet}</span>
      ) : (
        <span className={styles.text}>{value}</span>
      );
    }
  }
}

function diffColumns({
  from,
  to,
  fromLabel,
  toLabel,
  relatedNames,
}: {
  from: DiffVersion;
  to: DiffVersion;
  fromLabel: string;
  toLabel: string;
  relatedNames: ReadonlyMap<string, string>;
}): Column<DiffField>[] {
  return [
    {
      id: "field",
      header: copy.field,
      rowHeader: true,
      cell: (field) => termFieldLabel(field),
    },
    {
      id: "from",
      header: fromLabel,
      cell: (field) => (
        <Value
          field={field}
          version={from}
          other={to}
          side="before"
          names={relatedNames}
        />
      ),
    },
    {
      id: "to",
      header: toLabel,
      cell: (field) => (
        <Value
          field={field}
          version={to}
          other={from}
          side="after"
          names={relatedNames}
        />
      ),
    },
  ];
}

export function TermDiff({
  from,
  to,
  fromLabel,
  toLabel,
  relatedNames = new Map(),
  captionHidden = false,
}: Readonly<{
  from: DiffVersion;
  to: DiffVersion;
  /** The column headings: the version numbers ("1.0", "Based on 1.0"). */
  fromLabel: string;
  toLabel: string;
  /** Names of related terms the page already knows (id -> name). */
  relatedNames?: ReadonlyMap<string, string>;
  /** Keep the caption for screen readers only, under a card that already names the diff. */
  captionHidden?: boolean;
}>) {
  const fields = changedFields(from, to);
  if (fields.length === 0)
    return <p className={styles.same}>{copy.noChanges}</p>;
  const columns = diffColumns({
    from,
    to,
    fromLabel,
    toLabel,
    relatedNames,
  });
  return (
    <div className={styles.diff}>
      <div className={styles.wide}>
        <DataTable
          caption={copy.caption(fromLabel, toLabel)}
          captionHidden={captionHidden}
          columns={columns}
          rows={fields}
          getRowId={(field) => field}
        />
      </div>
      <div className={styles.narrow}>
        {captionHidden ? (
          <VisuallyHidden>{copy.caption(fromLabel, toLabel)}</VisuallyHidden>
        ) : (
          <p className={styles.caption}>{copy.caption(fromLabel, toLabel)}</p>
        )}
        <ul className={styles.blocks}>
          {fields.map((field) => (
            <li key={field} className={styles.block}>
              <p className={styles.fieldName}>{termFieldLabel(field)}</p>
              <dl className={styles.sides}>
                <div className={styles.side}>
                  <dt>
                    {copy.before} ({fromLabel})
                  </dt>
                  <dd>
                    <Value
                      field={field}
                      version={from}
                      other={to}
                      side="before"
                      names={relatedNames}
                    />
                  </dd>
                </div>
                <div className={styles.side}>
                  <dt>
                    {copy.after} ({toLabel})
                  </dt>
                  <dd>
                    <Value
                      field={field}
                      version={to}
                      other={from}
                      side="after"
                      names={relatedNames}
                    />
                  </dd>
                </div>
              </dl>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
