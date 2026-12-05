// One term in the draft editor's Glossary panel: its meaning, type, classification, owner,
// allowed values and unit, the version a link would name, and the two writes into the draft.
// "Insert column" adds the term's column at the cursor; "Link to this column" binds the column
// under the cursor when it has no binding yet. Both come from the 21-03 engine, so only the
// inserted text changes, and an action that cannot be done safely is disabled with its reason in
// words (never a guess). A Proposed term can be used, under a warning that it is not approved.
import { ArrowLeft, Link2, ListPlus } from "lucide-react";
import { useDeferredValue, useId, useMemo, type ReactNode } from "react";
import type { GlossaryTerm, GlossaryTermVersion } from "@/api/types";
import { Alert } from "@/components/Alert";
import { Button } from "@/components/Button";
import { ProblemAlert } from "@/components/ProblemAlert";
import { Skeleton } from "@/components/states";
import type { DocumentLanguage } from "@/features/editor/pointerMap";
import { problemOf } from "@/lib/unexpected";
import { useTerm } from "../api";
import { glossaryCopy } from "../copy";
import { OwnerName } from "../owner";
import { TermBadges } from "../TermBadges";
import {
  bindColumnEdit,
  insertColumnEdit,
  isEditRefusal,
  type EditRefusalReason,
  type TextEdit,
} from "./columnEdit";
import { columnAt, parseDocumentModel } from "./documentModel";
import styles from "./GlossaryPanel.module.css";

const copy = glossaryCopy.picker;

/**
 * The version a binding names: the approved version of an approved term, else the proposal (a
 * new term not approved yet). Null when the caller can read neither.
 */
export function linkableVersion(
  term: GlossaryTerm,
): GlossaryTermVersion | null {
  if (term.state === "approved" && term.current_version)
    return term.current_version;
  return term.proposal ?? term.current_version;
}

export type PickerEdit = { edit: TextEdit; message: string };

type Availability =
  { ok: true } | { ok: false; reason: EditRefusalReason; message: string };

function availability(
  result: TextEdit | { reason: EditRefusalReason },
): Availability {
  return isEditRefusal(result)
    ? {
        ok: false,
        reason: result.reason,
        message: copy.refusals[result.reason],
      }
    : { ok: true };
}

export function PickerTermDetail({
  termId,
  text,
  language,
  cursor,
  cursorOffset,
  onEdit,
  onBack,
}: Readonly<{
  termId: string;
  text: string;
  language: DocumentLanguage;
  /** The cursor offset the panel last read from the editor (null: unknown). */
  cursor: number | null;
  /** Reads the editor's cursor again, at the moment of a click. */
  cursorOffset: () => number | null;
  onEdit: (change: PickerEdit) => void;
  onBack: () => void;
}>) {
  const ids = useId();
  const term = useTerm(termId);
  const version = term.data ? linkableVersion(term.data) : null;
  // Parsing a large draft on every keystroke would slow typing; the check follows the buffer a
  // moment later, and each click checks the live text again.
  const checkedText = useDeferredValue(text);
  const offset = cursor ?? -1;
  const checks = useMemo(() => {
    if (!version) return null;
    const model = parseDocumentModel(checkedText, language);
    const column = model ? columnAt(model, offset) : null;
    return {
      insert: availability(
        insertColumnEdit(checkedText, language, offset, version),
      ),
      link: availability(
        bindColumnEdit(checkedText, language, offset, version),
      ),
      column: column?.name ?? null,
    };
  }, [checkedText, language, offset, version]);

  const back = (
    <Button variant="ghost" size="small" icon={ArrowLeft} onClick={onBack}>
      {copy.back}
    </Button>
  );
  if (term.isPending)
    return (
      <div className={styles.detail}>
        {back}
        <Skeleton label={copy.loadingTerm} rows={5} />
      </div>
    );
  if (term.error)
    return (
      <div className={styles.detail}>
        {back}
        <ProblemAlert problem={problemOf(term.error)} />
      </div>
    );
  if (!version || !checks)
    return (
      <div className={styles.detail}>
        {back}
        <Alert intent="info">{copy.noVersion}</Alert>
      </div>
    );

  function run(kind: "insert" | "link") {
    if (!version) return;
    const at = cursorOffset() ?? -1;
    const result =
      kind === "insert"
        ? insertColumnEdit(text, language, at, version)
        : bindColumnEdit(text, language, at, version);
    if (isEditRefusal(result)) return;
    onEdit({
      edit: result,
      message:
        kind === "insert"
          ? copy.inserted(version.name)
          : copy.linked(version.name),
    });
  }

  const proposed = version.state !== "approved";
  const reasons = [checks.insert, checks.link].flatMap((check) =>
    check.ok ? [] : [check.message],
  );
  const uniqueReasons = [...new Set(reasons)];
  const reasonId = (check: Availability) =>
    check.ok
      ? undefined
      : `${ids}-reason-${String(uniqueReasons.indexOf(check.message))}`;
  const facts: [string, ReactNode][] = [
    [copy.meaning, version.meaning],
    [copy.logicalType, version.logical_type],
  ];
  if (version.format) facts.push([copy.format, version.format]);
  facts.push([copy.owner, <OwnerName key="owner" owner={version.owner} />]);
  if (version.allowed_values.length > 0)
    facts.push([copy.allowedValues, version.allowed_values.join(", ")]);
  if (version.unit) facts.push([copy.unit, version.unit]);
  facts.push([copy.linksVersion, String(version.major)]);

  return (
    <div className={styles.detail}>
      {back}
      <div className={styles.detailHead}>
        <h3 className={styles.detailTitle}>{version.name}</h3>
        <TermBadges
          state={version.state}
          classification={version.classification}
          pii={version.pii}
        />
      </div>
      {proposed ? (
        <Alert intent="warning" title={copy.proposedTitle}>
          {copy.proposedBody}
        </Alert>
      ) : null}
      <dl className={styles.facts}>
        {facts.map(([label, value]) => (
          <div key={label} className={styles.fact}>
            <dt>{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      {checks.column !== null ? (
        <p className={styles.muted}>{copy.linkTarget(checks.column)}</p>
      ) : null}
      <div className={styles.actions}>
        <Button
          variant="primary"
          size="small"
          icon={ListPlus}
          disabled={!checks.insert.ok}
          aria-describedby={reasonId(checks.insert)}
          onClick={() => {
            run("insert");
          }}
        >
          {copy.insert}
        </Button>
        <Button
          variant="secondary"
          size="small"
          icon={Link2}
          disabled={!checks.link.ok}
          aria-describedby={reasonId(checks.link)}
          onClick={() => {
            run("link");
          }}
        >
          {copy.link}
        </Button>
      </div>
      {uniqueReasons.length > 0 ? (
        <ul className={styles.reasons}>
          {uniqueReasons.map((reason, index) => (
            <li key={reason} id={`${ids}-reason-${String(index)}`}>
              {reason}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
