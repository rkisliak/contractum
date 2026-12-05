// The term form: /glossary/terms/new ("Propose a term") and /glossary/terms/$termId/edit ("Propose
// a change to {name}"). A full page in three Card sections, Meaning, Technical spec and Governance,
// with the live ODCS column preview beside them from 1280px (sticky, in its own column, so it never
// covers the focused field) and after Governance below 1280px. Every core field is required (name,
// meaning, logical type, classification, PII and owner) and nothing has a default except the owner
// (the caller) and the scope (from `?folder=` or the caller's only folder). Required-field errors
// appear on submit: a danger Alert "Fix {n} fields to submit" lists each as a link that focuses it,
// and focus moves to that Alert. Server field errors map onto their fields.
//
// While a name is typed (400 ms, at least 3 characters) the server's similar-term check runs: an
// approved term with this name in the folder chain is the Name field's error, the rest a warning
// list under it. A change asks the server, without writing, which change type and version it would
// get, and shows it as a neutral hint above the action bar. Leaving with unsaved changes asks
// first. The API checks every field again; the form only guides.
//
// The candidate page's Promote dialog embeds the form in "promote" mode: it posts the candidate's
// promotion instead of a proposal, lands on the new Proposed term, and shows 409 term-name-taken
// as the Name field's error.
import { useBlocker, useNavigate } from "@tanstack/react-router";
import {
  useEffect,
  useId,
  useRef,
  useState,
  type ReactNode,
  type SubmitEvent,
} from "react";
import { mapFieldErrors } from "@/api/fieldErrors";
import type { Problem } from "@/api/problem";
import type {
  Folder,
  GlossaryTerm,
  GlossaryTermProposal,
  GlossaryTermVersion,
} from "@/api/types";
import { Alert } from "@/components/Alert";
import { Button } from "@/components/Button";
import { Card } from "@/components/Card";
import {
  Combobox,
  type ComboboxOption,
  type ComboboxStatus,
} from "@/components/Combobox";
import { Dialog } from "@/components/Dialog";
import {
  nameRuleError,
  SelectField,
  TextareaField,
  TextField,
  TokenChips,
  TokenListField,
} from "@/components/form";
import { NotFound } from "@/components/NotFound";
import { PageHeader } from "@/components/PageHeader";
import { ProblemAlert } from "@/components/ProblemAlert";
import { NotAvailable, Skeleton } from "@/components/states";
import { useToast } from "@/components/Toast";
import {
  holdsAny,
  useHeldAccess,
  type HeldAccess,
} from "@/features/access/useHeldAccess";
import { useMe } from "@/features/access/useMe";
import {
  PrincipalPicker,
  type PickedPrincipal,
} from "@/features/admin/PrincipalPicker";
import { useFolderList } from "@/features/folders/api";
import { FolderSelect } from "@/features/folders/FolderSelect";
import { isNotFound, problemOf } from "@/lib/unexpected";
import {
  RELATED_MIN_CHARS,
  useChangeCheck,
  usePromoteCandidate,
  useProposeChange,
  useProposeTerm,
  useRelatedTermOptions,
  useProposal,
  useSimilarTerms,
  useTerm,
  useTermNames,
} from "./api";
import {
  ClassificationField,
  PiiField,
  type PiiChoice,
} from "./ClassificationField";
import {
  breakingReasons,
  glossaryCopy,
  LOGICAL_TYPES,
  type Classification,
} from "./copy";
import { NearDuplicates } from "./NearDuplicates";
import { OdcsColumnPreview } from "./OdcsColumnPreview";
import { useOwnerLabel } from "./owner";
import { useTermFolderCapabilities } from "./TermPage";
import { useScopeLabel } from "./TermOverview";
import styles from "./TermForm.module.css";

const copy = glossaryCopy.form;

// The server's limits (dc_contracts.glossary.fields); the API enforces them again.
export const LIMITS = {
  name: 120,
  meaning: 2000,
  synonyms: 20,
  examples: 10,
  example: 200,
  allowedValues: 100,
  allowedValue: 200,
  format: 64,
  unit: 32,
  related: 20,
} as const;

/** The debounce of the similar-term and change checks. */
export const CHECK_DEBOUNCE_MS = 400;

type OwnerType = GlossaryTermProposal["owner"]["type"];
const OWNER_TYPES: readonly OwnerType[] = [
  "user",
  "local_group",
  "entra_group",
];

export type RelatedTerm = { id: string; name: string };

export type TermFormValues = {
  name: string;
  meaning: string;
  synonyms: string[];
  examples: string[];
  logicalType: string;
  format: string;
  allowedValues: string[];
  unit: string;
  folderId: string;
  classification: Classification | "";
  pii: PiiChoice;
  owner: PickedPrincipal | null;
  related: RelatedTerm[];
};

type FieldKey =
  | "name"
  | "meaning"
  | "synonyms"
  | "examples"
  | "logicalType"
  | "format"
  | "allowedValues"
  | "unit"
  | "folderId"
  | "classification"
  | "pii"
  | "owner"
  | "related";

/** Each field's control id: the summary links focus it. */
const FIELD_IDS: Record<FieldKey, string> = {
  name: "term-name",
  meaning: "term-meaning",
  synonyms: "term-synonyms",
  examples: "term-examples",
  logicalType: "term-logical-type",
  format: "term-format",
  allowedValues: "term-allowed-values",
  unit: "term-unit",
  folderId: "term-scope",
  classification: "term-classification",
  pii: "term-pii",
  owner: "term-owner",
  related: "term-related",
};

const FIELD_LABELS: Record<FieldKey, string> = {
  name: copy.name,
  meaning: copy.meaning,
  synonyms: copy.synonyms,
  examples: copy.examples,
  logicalType: copy.logicalType,
  format: copy.format,
  allowedValues: copy.allowedValues,
  unit: copy.unit,
  folderId: copy.scope,
  classification: copy.classification,
  pii: copy.pii,
  owner: copy.owner,
  related: copy.related,
};

/** The summary lists errors in form order. */
const FIELD_ORDER = Object.keys(FIELD_IDS) as FieldKey[];

/** A server field (the request body's first segment) to the form field it belongs to. */
const SERVER_FIELDS: Record<string, FieldKey> = {
  name: "name",
  meaning: "meaning",
  synonyms: "synonyms",
  examples: "examples",
  logical_type: "logicalType",
  format: "format",
  allowed_values: "allowedValues",
  unit: "unit",
  classification: "classification",
  pii: "pii",
  owner: "owner",
  related_term_ids: "related",
};

type Errors = Partial<Record<FieldKey, string>>;

/** The value after `ms` without a change (the checks wait until typing pauses). */
export function useDebouncedValue<T>(value: T, ms: number): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setSettled(value);
    }, ms);
    return () => {
      window.clearTimeout(timer);
    };
  }, [value, ms]);
  return settled;
}

/**
 * The folders the caller may propose a term in: below a folder where it holds glossary:propose,
 * up to the nearest folder that blocks inheritance (its own grants still count). A Global admin
 * may propose everywhere. This only narrows the choice; the API checks the folder again.
 */
export function proposableFolders(
  folders: readonly Folder[],
  held: HeldAccess,
): Folder[] {
  return foldersHolding(folders, held, "glossary:propose");
}

/**
 * The folders where the caller holds `permission`: below a folder whose grant carries it, up to
 * the nearest folder that blocks inheritance (its own grants still count). A Global admin holds it
 * everywhere. This only narrows a choice; the API checks the folder again.
 */
export function foldersHolding(
  folders: readonly Folder[],
  held: HeldAccess,
  permission: string,
): Folder[] {
  if (held.me.assignments.some((a) => a.role === "global_admin"))
    return [...folders];
  const granted = new Set(
    held.byFolder
      .filter((entry) => entry.permissions.includes(permission))
      .map((entry) => entry.folderId),
  );
  const byId = new Map(folders.map((folder) => [folder.id, folder]));
  return folders.filter((folder) => {
    for (
      let current: Folder | undefined = folder;
      current !== undefined;
      current =
        current.parent_id === null ? undefined : byId.get(current.parent_id)
    ) {
      if (granted.has(current.id)) return true;
      if (current.block_inheritance) return false;
    }
    return false;
  });
}

export function emptyValues(
  folderId: string,
  owner: PickedPrincipal | null,
): TermFormValues {
  return {
    name: "",
    meaning: "",
    synonyms: [],
    examples: [],
    logicalType: "",
    format: "",
    allowedValues: [],
    unit: "",
    folderId,
    classification: "",
    pii: "",
    owner,
    related: [],
  };
}

function isClassification(value: string): value is Classification {
  return ["public", "internal", "confidential", "restricted"].includes(value);
}

/**
 * The form values of an existing version: a change starts from the approved content, "Propose
 * again" from the rejected one.
 */
export function valuesOfVersion(
  version: GlossaryTermVersion,
  term: {
    folder_id: string;
    /** The related terms the caller can see, with their names. */
    related?: readonly { id: string; name: string }[] | null;
  },
  ownerLabel: string,
): TermFormValues {
  const ownerType = OWNER_TYPES.find((type) => type === version.owner.type);
  const visible = new Map(
    (term.related ?? []).map((related) => [related.id, related.name]),
  );
  return {
    name: version.name,
    meaning: version.meaning,
    synonyms: [...version.synonyms],
    examples: [...version.examples],
    logicalType: version.logical_type,
    format: version.format ?? "",
    allowedValues: [...version.allowed_values],
    unit: version.unit ?? "",
    folderId: term.folder_id,
    classification: isClassification(version.classification)
      ? version.classification
      : "",
    pii: version.pii ? "yes" : "no",
    owner:
      ownerType === undefined
        ? null
        : { type: ownerType, id: version.owner.id, label: ownerLabel },
    // Only related terms the caller can see: the API refuses any other.
    related: version.related_term_ids.flatMap((id) => {
      const name = visible.get(id);
      return name === undefined ? [] : [{ id, name }];
    }),
  };
}

/** The request body; null while a required field is missing (nothing to send yet). */
export function bodyOf(values: TermFormValues): GlossaryTermProposal | null {
  const owner = values.owner;
  const ownerType = OWNER_TYPES.find((type) => type === owner?.type);
  if (
    values.name.trim() === "" ||
    values.meaning.trim() === "" ||
    values.logicalType === "" ||
    values.classification === "" ||
    values.pii === "" ||
    owner === null ||
    ownerType === undefined ||
    owner.id === ""
  )
    return null;
  const format = values.format.trim();
  const unit = values.unit.trim();
  return {
    name: values.name.trim(),
    meaning: values.meaning.trim(),
    synonyms: values.synonyms,
    examples: values.examples,
    logical_type: values.logicalType as GlossaryTermProposal["logical_type"],
    format: format === "" ? null : format,
    allowed_values: values.allowedValues,
    unit: unit === "" ? null : unit,
    classification: values.classification,
    pii: values.pii === "yes",
    owner: { type: ownerType, id: owner.id },
    related_term_ids: values.related.map((related) => related.id),
  };
}

/** A comparable form of the values: the owner by type and id, never by its label. */
function fingerprint(values: TermFormValues): string {
  return JSON.stringify({
    ...values,
    owner: values.owner === null ? null : [values.owner.type, values.owner.id],
  });
}

/** Required fields and the name rule; a blocking similar term is the name's error too. */
function validate(
  values: TermFormValues,
  nameTaken: string | undefined,
): Errors {
  const errors: Errors = {};
  if (values.name.trim() === "") errors.name = copy.errors.name;
  else {
    const rule = nameRuleError(values.name);
    if (rule !== undefined) errors.name = rule;
    else if (nameTaken !== undefined) errors.name = nameTaken;
  }
  if (values.meaning.trim() === "") errors.meaning = copy.errors.meaning;
  if (values.logicalType === "") errors.logicalType = copy.errors.logicalType;
  if (values.folderId === "") errors.folderId = copy.errors.scope;
  if (values.classification === "")
    errors.classification = copy.errors.classification;
  if (values.pii === "") errors.pii = copy.errors.pii;
  if (values.owner === null) errors.owner = copy.errors.owner;
  return errors;
}

/** Server field errors (`/body/<field>/...`) onto the form's fields; the rest stay in the problem. */
function mapServerErrors(problem: Problem): {
  fieldErrors: Errors;
  rest: Problem | null;
} {
  if (problem.kind !== "problem" || problem.errors.length === 0)
    return { fieldErrors: {}, rest: problem };
  const pointers: Record<string, string> = {};
  const normalized = problem.errors.map((error) => {
    const segment = /^\/body\/([^/]+)/.exec(error.pointer)?.[1];
    const field = segment === undefined ? undefined : SERVER_FIELDS[segment];
    if (field === undefined) return error;
    const pointer = `/${field}`;
    pointers[pointer] = field;
    return { ...error, pointer };
  });
  const mapped = mapFieldErrors({ ...problem, errors: normalized }, pointers);
  return {
    fieldErrors: mapped.fieldErrors,
    rest:
      mapped.unmapped.length === 0
        ? null
        : { ...problem, errors: mapped.unmapped },
  };
}

/** Focuses a field's control: the input itself, or the checked (else first) radio of a group. */
function focusField(key: FieldKey) {
  const element = document.getElementById(FIELD_IDS[key]);
  if (element === null) return;
  const target =
    element instanceof HTMLInputElement ||
    element instanceof HTMLSelectElement ||
    element instanceof HTMLTextAreaElement
      ? element
      : (element.querySelector<HTMLElement>("input:checked") ??
        element.querySelector<HTMLElement>("input, select, textarea"));
  target?.focus();
}

type FormMode =
  | { kind: "new" }
  | { kind: "change"; term: GlossaryTerm; version: GlossaryTermVersion }
  /** A new term promoted from a glossary candidate (the candidate page's Promote dialog). */
  | { kind: "promote"; candidateId: string };

function submitLabel(kind: FormMode["kind"]): string {
  if (kind === "change") return copy.submitChange;
  return kind === "promote" ? copy.submitPromote : copy.submitNew;
}

/** The major the preview links: a change's expected one, none for a new term. */
function previewMajor(
  mode: FormMode,
  provisional: number | undefined,
): number | null {
  return mode.kind === "change" ? (provisional ?? mode.version.major) : null;
}

function leaveLabel(kind: FormMode["kind"]): string {
  return kind === "change" ? copy.backToTerm : copy.discard;
}

export function TermForm({
  mode,
  initial,
  baseline = initial,
  folderOptions,
  onDone,
  onCancel,
}: Readonly<{
  mode: FormMode;
  initial: TermFormValues;
  /**
   * What a change is measured against for the change hint: the approved content. It differs from
   * `initial` when "Propose again" pre-fills a rejected change.
   */
  baseline?: TermFormValues;
  /** The folders a new term may go to (a change keeps its folder). */
  folderOptions?: readonly Folder[];
  /**
   * Embedded mode (the draft editor's propose dialog): called with the created term instead of
   * opening its page. The router guard is off, because the dialog, not a route, holds the form.
   */
  onDone?: (term: GlossaryTerm) => void;
  /** Embedded mode: called by the cancel button instead of leaving the page. */
  onCancel?: () => void;
}>) {
  const navigate = useNavigate();
  const toast = useToast();
  const ids = useId();
  const termId = mode.kind === "change" ? mode.term.id : null;
  const [values, setValues] = useState(initial);
  const [errors, setErrors] = useState<Errors>({});
  const [summary, setSummary] = useState(false);
  // Counts failed submits: focus moves to the summary once per submit, never while fixing fields.
  const [failedSubmits, setFailedSubmits] = useState(0);
  const [problem, setProblem] = useState<Problem | null>(null);
  const summaryRef = useRef<HTMLDivElement>(null);
  const problemRef = useRef<HTMLDivElement>(null);
  const leaving = useRef(false);
  const proposeTerm = useProposeTerm();
  const proposeChange = useProposeChange(termId ?? "");
  const promote = usePromoteCandidate(
    mode.kind === "promote" ? mode.candidateId : "",
  );
  const pending =
    proposeTerm.isPending || proposeChange.isPending || promote.isPending;
  const scopeOf = useScopeLabel();

  const dirty = fingerprint(values) !== fingerprint(initial);
  const embedded = onDone !== undefined || onCancel !== undefined;
  const blocker = useBlocker({
    shouldBlockFn: () => !embedded && dirty && !leaving.current,
    enableBeforeUnload: () => !embedded && dirty && !leaving.current,
    withResolver: true,
  });

  // Similar terms for the name as typed (debounced), in the chosen folder's chain.
  const debouncedName = useDebouncedValue(values.name, CHECK_DEBOUNCE_MS);
  const similar = useSimilarTerms(debouncedName, values.folderId, termId);
  const similarItems = similar.data ?? [];
  const blocking = similarItems.find(
    (item) => item.blocking && item.state === "approved",
  );
  const nameTaken =
    blocking === undefined
      ? undefined
      : copy.errors.nameTaken(scopeOf(blocking.folder_id));
  const warnings = similarItems.filter((item) => item !== blocking);

  // The change hint: what the server would make of this change (no write).
  const body = bodyOf(values);
  const checkBody = useDebouncedValue(
    mode.kind === "change" &&
      mode.term.current_version !== null &&
      fingerprint(values) !== fingerprint(baseline)
      ? body
      : null,
    CHECK_DEBOUNCE_MS,
  );
  const check = useChangeCheck(termId ?? "", checkBody);
  const checkProblem =
    check.error !== null && problemOf(check.error).status === 409
      ? problemOf(check.error)
      : null;

  useEffect(() => {
    if (failedSubmits > 0) summaryRef.current?.focus();
  }, [failedSubmits]);
  useEffect(() => {
    if (problem !== null) problemRef.current?.focus();
  }, [problem]);

  function update<K extends keyof TermFormValues>(
    key: K,
    value: TermFormValues[K],
  ) {
    setValues((current) => ({ ...current, [key]: value }));
    // A field's error clears once it is edited; the summary follows.
    if (key in errors) {
      setErrors((current) =>
        Object.fromEntries(
          Object.entries(current).filter(([field]) => field !== key),
        ),
      );
    }
  }

  function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    setProblem(null);
    const found = validate(values, nameTaken);
    const payload = bodyOf(values);
    if (Object.keys(found).length > 0 || payload === null) {
      setErrors(found);
      setSummary(true);
      setFailedSubmits((count) => count + 1);
      return;
    }
    setErrors({});
    setSummary(false);
    const onSuccess = (term: GlossaryTerm) => {
      leaving.current = true;
      toast({ title: copy.submitted(payload.name), intent: "success" });
      if (onDone) {
        onDone(term);
        return;
      }
      void navigate({
        to: "/glossary/terms/$termId",
        params: { termId: term.id },
      });
    };
    const onError = (error: unknown) => {
      const found = problemOf(error);
      const { fieldErrors, rest } = mapServerErrors(found);
      if (Object.keys(fieldErrors).length > 0) {
        setErrors(fieldErrors);
        setSummary(true);
        setFailedSubmits((count) => count + 1);
      }
      setProblem(rest);
    };
    if (mode.kind === "promote") {
      promote.mutate(
        { ...payload, folder_id: values.folderId },
        {
          onSuccess: (result) => {
            leaving.current = true;
            toast({ title: copy.promoted(payload.name), intent: "success" });
            void navigate({
              to: "/glossary/terms/$termId",
              params: { termId: result.term_id },
            });
          },
          onError: (error) => {
            const found = problemOf(error);
            // 409 term-name-taken carries no field pointer: it is the Name field's error.
            if (found.kind === "problem" && found.slug === "term-name-taken") {
              setErrors({ name: found.detail ?? copy.errors.name });
              setSummary(true);
              setFailedSubmits((count) => count + 1);
              return;
            }
            onError(error);
          },
        },
      );
    } else if (mode.kind === "change")
      proposeChange.mutate(payload, { onSuccess, onError });
    else
      proposeTerm.mutate(
        { folderId: values.folderId, body: payload },
        { onSuccess, onError },
      );
  }

  function leave() {
    if (onCancel) onCancel();
    else if (mode.kind === "change")
      void navigate({
        to: "/glossary/terms/$termId",
        params: { termId: mode.term.id },
      });
    else void navigate({ to: "/glossary/terms" });
  }

  const shownErrors = FIELD_ORDER.filter((key) => errors[key] !== undefined);
  const nameError = errors.name ?? nameRuleError(values.name) ?? nameTaken;
  const provisionalMajor = check.data
    ? Number(check.data.provisional_version.split(".")[0])
    : undefined;

  const preview = (
    <Card title={copy.previewCard}>
      <OdcsColumnPreview
        helper={copy.previewHelper}
        term={{
          term_id: termId,
          major: previewMajor(mode, provisionalMajor),
          name: values.name,
          meaning: values.meaning,
          logical_type: values.logicalType,
          format: values.format,
          classification: values.classification,
          examples: values.examples,
          allowed_values: values.allowedValues,
          synonyms: values.synonyms,
          unit: values.unit,
        }}
      />
    </Card>
  );

  return (
    <>
      <form className={styles.form} noValidate onSubmit={onSubmit}>
        {/* The form column and the preview column are the page's two primary blocks. */}
        <div className={styles.main} data-primary-block="">
          {summary && shownErrors.length > 0 ? (
            <div ref={summaryRef} tabIndex={-1} className={styles.focusTarget}>
              <Alert intent="danger" title={copy.fixFields(shownErrors.length)}>
                <ul className={styles.summaryList}>
                  {shownErrors.map((key) => (
                    <li key={key}>
                      <a
                        href={`#${FIELD_IDS[key]}`}
                        className={styles.summaryLink}
                        onClick={(event) => {
                          event.preventDefault();
                          focusField(key);
                        }}
                      >
                        {FIELD_LABELS[key]}
                      </a>
                    </li>
                  ))}
                </ul>
              </Alert>
            </div>
          ) : null}
          {problem ? (
            <div ref={problemRef} tabIndex={-1} className={styles.focusTarget}>
              <ProblemAlert problem={problem} context="action" />
            </div>
          ) : null}

          <Card title={copy.meaningCard}>
            <div className={styles.fields}>
              <div className={styles.nameField}>
                <TextField
                  id={FIELD_IDS.name}
                  label={copy.name}
                  helper={copy.nameHelper}
                  autoComplete="off"
                  maxLength={LIMITS.name}
                  value={values.name}
                  error={nameError}
                  onChange={(event) => {
                    update("name", event.target.value);
                  }}
                />
                <NearDuplicates items={warnings} />
              </div>
              <div className={styles.meaningField}>
                <TextareaField
                  id={FIELD_IDS.meaning}
                  label={copy.meaning}
                  helper={copy.meaningHelper}
                  rows={4}
                  maxLength={LIMITS.meaning}
                  value={values.meaning}
                  error={errors.meaning}
                  onChange={(event) => {
                    update("meaning", event.target.value);
                  }}
                />
                <p className={styles.counter}>
                  {copy.meaningCount(values.meaning.length, LIMITS.meaning)}
                </p>
              </div>
              <TokenListField
                id={FIELD_IDS.synonyms}
                label={copy.synonyms}
                helper={copy.synonymsHelper}
                optional
                itemLabel={copy.synonymItem}
                max={LIMITS.synonyms}
                maxLength={LIMITS.name}
                validate={nameRuleError}
                messages={copy.errors}
                values={values.synonyms}
                error={errors.synonyms}
                onChange={(next) => {
                  update("synonyms", next);
                }}
              />
              <TokenListField
                id={FIELD_IDS.examples}
                label={copy.examples}
                helper={copy.examplesHelper}
                optional
                monospace
                itemLabel={copy.exampleItem}
                max={LIMITS.examples}
                maxLength={LIMITS.example}
                messages={copy.errors}
                values={values.examples}
                error={errors.examples}
                onChange={(next) => {
                  update("examples", next);
                }}
              />
            </div>
          </Card>

          <Card title={copy.specCard}>
            <div className={styles.fields}>
              <SelectField
                id={FIELD_IDS.logicalType}
                label={copy.logicalType}
                placeholder={copy.logicalTypePlaceholder}
                options={LOGICAL_TYPES.map((type) => ({
                  value: type,
                  label: type,
                }))}
                value={values.logicalType}
                error={errors.logicalType}
                onChange={(event) => {
                  update("logicalType", event.target.value);
                }}
              />
              <TextField
                id={FIELD_IDS.format}
                label={copy.format}
                helper={copy.formatHelper}
                optional
                autoComplete="off"
                maxLength={LIMITS.format}
                value={values.format}
                error={errors.format}
                onChange={(event) => {
                  update("format", event.target.value);
                }}
              />
              <TokenListField
                id={FIELD_IDS.allowedValues}
                label={copy.allowedValues}
                helper={copy.allowedValuesHelper}
                optional
                monospace
                itemLabel={copy.allowedValueItem}
                max={LIMITS.allowedValues}
                maxLength={LIMITS.allowedValue}
                messages={copy.errors}
                values={values.allowedValues}
                error={errors.allowedValues}
                onChange={(next) => {
                  update("allowedValues", next);
                }}
              />
              <TextField
                id={FIELD_IDS.unit}
                label={copy.unit}
                helper={copy.unitHelper}
                optional
                autoComplete="off"
                maxLength={LIMITS.unit}
                value={values.unit}
                error={errors.unit}
                onChange={(event) => {
                  update("unit", event.target.value);
                }}
              />
            </div>
          </Card>

          <Card title={copy.governanceCard}>
            <div className={styles.fields}>
              {mode.kind === "change" ? (
                <TextField
                  id={FIELD_IDS.folderId}
                  label={copy.scope}
                  helper={copy.scopeHelper}
                  autoComplete="off"
                  readOnly
                  value={scopeOf(values.folderId)}
                />
              ) : (
                <FolderSelect
                  id={FIELD_IDS.folderId}
                  label={copy.scope}
                  helper={copy.scopeHelper}
                  placeholder={copy.scopePlaceholder}
                  controlSize="default"
                  value={values.folderId}
                  error={errors.folderId}
                  filter={(folder) =>
                    folderOptions?.some((option) => option.id === folder.id) ??
                    true
                  }
                  onChange={(folderId) => {
                    update("folderId", folderId);
                  }}
                />
              )}
              <ClassificationField
                id={FIELD_IDS.classification}
                value={values.classification}
                error={errors.classification}
                onChange={(next) => {
                  update("classification", next);
                }}
              />
              <PiiField
                id={FIELD_IDS.pii}
                value={values.pii}
                error={errors.pii}
                onChange={(next) => {
                  update("pii", next);
                }}
              />
              <OwnerField
                initialOwner={initial.owner}
                value={values.owner}
                error={errors.owner}
                onChange={(next) => {
                  update("owner", next);
                }}
              />
              <RelatedTermsField
                id={`${ids}-related`}
                termId={termId}
                value={values.related}
                error={errors.related}
                onChange={(next) => {
                  update("related", next);
                }}
              />
              <div className={styles.fact}>
                <p className={styles.factLabel}>{copy.reviewBy}</p>
                <p className={styles.factText}>{copy.reviewByText}</p>
              </div>
            </div>
          </Card>
        </div>

        <aside
          className={styles.preview}
          aria-label={copy.previewCard}
          data-primary-block=""
        >
          <div className={styles.previewSticky}>{preview}</div>
        </aside>

        <div className={styles.tail}>
          {mode.kind === "change" ? (
            <ChangeHint
              check={check.data}
              problem={problem === null ? checkProblem : null}
            />
          ) : null}
          <div className={styles.actions}>
            <Button
              type="submit"
              variant="primary"
              size="small"
              busy={pending}
              busyLabel={copy.submitting}
            >
              {submitLabel(mode.kind)}
            </Button>
            <Button variant="ghost" size="small" onClick={leave}>
              {leaveLabel(mode.kind)}
            </Button>
          </div>
        </div>
      </form>
      <Dialog
        open={blocker.status === "blocked"}
        onOpenChange={(open) => {
          if (!open) blocker.reset?.();
        }}
        title={copy.leaveTitle}
        description={copy.leaveBody}
        footer={
          <>
            <Button
              variant="secondary"
              size="small"
              onClick={() => blocker.reset?.()}
            >
              {copy.keepEditing}
            </Button>
            <Button
              variant="danger"
              size="small"
              onClick={() => blocker.proceed?.()}
            >
              {copy.leavePage}
            </Button>
          </>
        }
      />
    </>
  );
}

function ChangeHint({
  check,
  problem,
}: Readonly<{
  check: ReturnType<typeof useChangeCheck>["data"];
  problem: Problem | null;
}>) {
  if (problem !== null)
    return <ProblemAlert problem={problem} context="action" />;
  if (check === undefined) return null;
  const reasons =
    check.change === "breaking" ? breakingReasons(check.reason_codes) : null;
  return (
    <Alert intent="neutral">
      <p>{copy.changeHint(check.change, check.provisional_version, reasons)}</p>
      {check.classification_lowered ? <p>{copy.loweredHint}</p> : null}
    </Alert>
  );
}

/** The owner: a user or a group. It starts as the caller (new) or the current owner (change). */
function OwnerField({
  initialOwner,
  value,
  error,
  onChange,
}: Readonly<{
  initialOwner: PickedPrincipal | null;
  value: PickedPrincipal | null;
  error?: string;
  onChange: (value: PickedPrincipal | null) => void;
}>) {
  // The current owner's display name arrives after the form: show it once it does.
  const initialLabel = useOwnerLabel(initialOwner);
  const shown =
    value !== null &&
    initialOwner !== null &&
    value.type === initialOwner.type &&
    value.id === initialOwner.id &&
    initialOwner.label === initialOwner.id
      ? { ...value, label: initialLabel }
      : value;
  return (
    <div id={FIELD_IDS.owner} className={styles.owner}>
      <PrincipalPicker
        types={["user", "local_group", "entra_group"]}
        value={shown}
        error={error}
        compact={{ label: copy.owner, helper: copy.ownerHelper }}
        onChange={onChange}
      />
    </div>
  );
}

/** Related terms: a search over the approved terms the caller can see, chips below. */
function RelatedTermsField({
  id,
  termId,
  value,
  error,
  onChange,
}: Readonly<{
  id: string;
  termId: string | null;
  value: RelatedTerm[];
  error?: string;
  onChange: (value: RelatedTerm[]) => void;
}>) {
  const [text, setText] = useState("");
  const [own, setOwn] = useState<string | undefined>(undefined);
  const [announcement, setAnnouncement] = useState("");
  const debounced = useDebouncedValue(text, CHECK_DEBOUNCE_MS);
  const options = useRelatedTermOptions(debounced);
  const chosen = new Set(value.map((related) => related.id));
  const offered = (options.data?.items ?? []).filter(
    (term) =>
      term.id !== termId && term.state === "approved" && !chosen.has(term.id),
  );
  const searching = text.trim().length >= RELATED_MIN_CHARS;
  let status: ComboboxStatus | null = null;
  if (searching) {
    if (options.isFetching || debounced !== text)
      status = { text: copy.relatedSearching, busy: true };
    else if (options.isError) status = { text: copy.relatedNoMatch };
    else if (offered.length === 0) status = { text: copy.relatedNoMatch };
    else if (options.data?.more)
      status = { text: copy.relatedNarrow(offered.length) };
  }
  const comboOptions: ComboboxOption[] = searching
    ? offered.map((term) => ({ key: term.id, label: term.name }))
    : [];
  return (
    <div className={styles.related}>
      <Combobox
        id={FIELD_IDS.related}
        label={copy.related}
        optional
        listLabel={`${copy.related} results`}
        controlSize="default"
        value={text}
        helper={copy.relatedHelper}
        error={error ?? own}
        options={comboOptions}
        status={status}
        onValueChange={(next) => {
          setText(next);
          setOwn(undefined);
        }}
        onSelect={(option) => {
          if (value.length >= LIMITS.related) {
            setOwn(copy.errors.tooMany(LIMITS.related));
            return;
          }
          onChange([...value, { id: option.key, name: option.label }]);
          setAnnouncement(`Added ${copy.relatedItem} ${option.label}`);
          setText("");
        }}
      />
      <TokenChips
        label={copy.related}
        chips={value.map((related) => ({
          key: related.id,
          label: related.name,
        }))}
        onRemove={(chip) => {
          onChange(value.filter((related) => related.id !== chip.key));
          setAnnouncement(`Removed ${copy.relatedItem} ${chip.label}`);
          document.getElementById(FIELD_IDS.related)?.focus();
        }}
      />
      <span id={`${id}-live`} className={styles.live} aria-live="polite">
        {announcement}
      </span>
    </div>
  );
}

function FormPage({
  title,
  breadcrumbs,
  children,
}: Readonly<{
  title: string;
  breadcrumbs: { label: string; to: string }[];
  children: ReactNode;
}>) {
  return (
    <>
      <PageHeader title={title} breadcrumbs={breadcrumbs} />
      {children}
    </>
  );
}

const GLOSSARY_CRUMBS = [
  { label: "Home", to: "/" },
  { label: glossaryCopy.title, to: "/glossary/terms" },
];

/**
 * "Propose again": the caller's rejected proposal `again` (a version id), read through the proposal
 * detail, with the names of its related terms the caller can see. `ready` is false while it loads;
 * `version` is null without `again`, for a proposal that is not rejected, or when it cannot be read
 * (the form then starts as it would without it).
 */
function useRejectedProposal(again: string | undefined) {
  const detail = useProposal(again ?? "", again !== undefined);
  const rejected =
    detail.data?.proposal.state === "rejected" ? detail.data : null;
  const names = useTermNames(rejected?.proposal.related_term_ids ?? []);
  if (again === undefined) return { ready: true, version: null } as const;
  if (detail.isPending || (rejected !== null && names === undefined))
    return { ready: false, version: null } as const;
  if (rejected === null || names === undefined)
    return { ready: true, version: null } as const;
  return {
    ready: true,
    version: rejected.proposal,
    folderId: rejected.folder_id,
    related: [...names].map(([id, name]) => ({ id, name })),
  } as const;
}

/** /glossary/terms/new: shown to callers who may propose somewhere. */
export function NewTermPage({
  folder,
  again,
}: Readonly<{
  folder?: string;
  /** A rejected new term of the caller's whose values pre-fill the form. */
  again?: string;
}>) {
  const held = useHeldAccess();
  const me = useMe();
  const folders = useFolderList();
  const rejected = useRejectedProposal(again);
  const title = copy.newTitle;
  if (
    held.data === undefined ||
    me.data === undefined ||
    folders.data === undefined ||
    !rejected.ready
  )
    return (
      <FormPage title={title} breadcrumbs={GLOSSARY_CRUMBS}>
        <Skeleton label={glossaryCopy.loadingTerm} rows={6} />
      </FormPage>
    );
  if (!holdsAny(held.data, "glossary:propose"))
    return (
      <FormPage title={title} breadcrumbs={GLOSSARY_CRUMBS}>
        <NotAvailable what={copy.notAvailableNew} />
      </FormPage>
    );
  const options = proposableFolders(folders.data.folders, held.data);
  const onlyOption = options.length === 1 ? (options[0]?.id ?? "") : "";
  const preselected =
    folder !== undefined && options.some((option) => option.id === folder)
      ? folder
      : onlyOption;
  const owner: PickedPrincipal = {
    type: "user",
    id: me.data.principal_id,
    label: me.data.display_name,
  };
  const prefill =
    rejected.version === null
      ? null
      : valuesOfVersion(
          rejected.version,
          {
            // The rejected term's folder, when the caller may still propose there.
            folder_id: options.some((option) => option.id === rejected.folderId)
              ? rejected.folderId
              : preselected,
            related: rejected.related,
          },
          rejected.version.owner.id,
        );
  return (
    <FormPage title={title} breadcrumbs={GLOSSARY_CRUMBS}>
      <TermForm
        mode={{ kind: "new" }}
        initial={prefill ?? emptyValues(preselected, owner)}
        folderOptions={options}
      />
    </FormPage>
  );
}

/** /glossary/terms/$termId/edit: a change to an approved term, for proposers in its folder. */
export function ChangeTermPage({
  termId,
  again,
}: Readonly<{
  termId: string;
  /** A rejected change of the caller's to this term whose values pre-fill the form. */
  again?: string;
}>) {
  const term = useTerm(termId);
  const caps = useTermFolderCapabilities(term.data?.folder_id);
  const rejected = useRejectedProposal(again);
  const version = term.data
    ? (term.data.current_version ?? term.data.proposal)
    : null;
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
  if (term.data === undefined || caps.isPending || !rejected.ready)
    return <Skeleton label={glossaryCopy.loadingTerm} rows={6} />;
  const data = term.data;
  const crumbs = [
    ...GLOSSARY_CRUMBS,
    { label: data.name, to: `/glossary/terms/${data.id}` },
  ];
  const title = copy.changeTitle(data.name);
  if (!caps.can("glossary:propose") || version === null)
    return (
      <FormPage title={title} breadcrumbs={crumbs}>
        <NotAvailable what={copy.notAvailableChange} />
      </FormPage>
    );
  const approved = valuesOfVersion(version, data, version.owner.id);
  return (
    <FormPage title={title} breadcrumbs={crumbs}>
      <TermForm
        key={version.id}
        mode={{ kind: "change", term: data, version }}
        // The owner's label is its id until identity names it (OwnerField shows the name then).
        initial={
          rejected.version?.term_id === data.id
            ? valuesOfVersion(
                rejected.version,
                { folder_id: data.folder_id, related: rejected.related },
                rejected.version.owner.id,
              )
            : approved
        }
        baseline={approved}
      />
    </FormPage>
  );
}
