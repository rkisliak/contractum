// The Meaning card of the candidate page: the name, definition and logical type a steward fixed on
// the candidate (each may still be "Not set"), which later prefill the promotion. "Fix meaning"
// turns the card into a small form with the term limits (name 120 characters and the name rule,
// definition 2,000, the logical types of the propose form); "Save meaning" sends PATCH with all
// three parts (an empty part clears it) and shows the saved values. Without `can_act` the button is
// disabled with the reason beside the actions; a closed candidate shows the values only. A refusal
// (409 candidate-closed) renders through ProblemAlert and refreshes the candidate.
import { useId, useState } from "react";
import { mapFieldErrors } from "@/api/fieldErrors";
import type { Problem } from "@/api/problem";
import type {
  GlossaryCandidate,
  GlossaryCandidateMeaningIn,
} from "@/api/types";
import { Button } from "@/components/Button";
import { Card } from "@/components/Card";
import {
  nameRuleError,
  SelectField,
  TextareaField,
  TextField,
} from "@/components/form";
import { ProblemAlert } from "@/components/ProblemAlert";
import { useToast } from "@/components/Toast";
import { problemOf } from "@/lib/unexpected";
import { useUpdateCandidateMeaning } from "./api";
import { glossaryCopy, LOGICAL_TYPES } from "./copy";
import { LIMITS } from "./TermForm";
import { Facts } from "./TermOverview";
import styles from "./Candidates.module.css";

const copy = glossaryCopy.candidateActions;

type Values = { name: string; definition: string; logicalType: string };

function valuesOf(detail: GlossaryCandidate): Values {
  return {
    name: detail.meaning?.name ?? "",
    definition: detail.meaning?.definition ?? "",
    logicalType: detail.meaning?.logical_type ?? "",
  };
}

/** The PATCH body: every part, with an empty one cleared (null). */
export function meaningBody(values: Values): GlossaryCandidateMeaningIn {
  const name = values.name.trim();
  const definition = values.definition.trim();
  const type = LOGICAL_TYPES.find((value) => value === values.logicalType);
  return {
    name: name === "" ? null : name,
    definition: definition === "" ? null : definition,
    logical_type: type ?? null,
  };
}

type FieldErrors = Partial<Record<keyof Values, string>>;

export function CandidateMeaningForm({
  detail,
  canEdit,
  disabledReasonId,
}: Readonly<{
  detail: GlossaryCandidate;
  /** Open and `can_act`: the button works. */
  canEdit: boolean;
  /** The id of the reason the actions are off, for the disabled button's description. */
  disabledReasonId?: string;
}>) {
  const id = useId();
  const toast = useToast();
  const update = useUpdateCandidateMeaning(detail.id);
  const [editing, setEditing] = useState(false);
  const [values, setValues] = useState<Values>(() => valuesOf(detail));
  const [errors, setErrors] = useState<FieldErrors>({});
  const [problem, setProblem] = useState<Problem | null>(null);
  const open = detail.state === "open";

  function start() {
    setValues(valuesOf(detail));
    setErrors({});
    setProblem(null);
    setEditing(true);
  }

  function save() {
    const nameError =
      values.name.trim() === "" ? undefined : nameRuleError(values.name);
    if (nameError !== undefined) {
      setErrors({ name: nameError });
      return;
    }
    setErrors({});
    setProblem(null);
    update.mutate(meaningBody(values), {
      onSuccess: () => {
        toast({ title: copy.meaningSaved, intent: "success" });
        setEditing(false);
      },
      onError: (error) => {
        const found = problemOf(error);
        const mapped = mapFieldErrors(found, {
          "/body/name": "name",
          "/body/definition": "definition",
          "/body/logical_type": "logicalType",
        });
        setErrors(mapped.fieldErrors);
        if (
          Object.keys(mapped.fieldErrors).length === 0 ||
          mapped.unmapped.length > 0
        )
          setProblem(found);
        // Someone else decided the candidate meanwhile: the page shows its new state.
        if (found.kind === "problem" && found.slug === "candidate-closed")
          setEditing(false);
      },
    });
  }

  if (!editing || !open)
    return (
      <Card
        title={copy.meaningCard}
        footer={
          open ? (
            <Button
              variant="secondary"
              size="small"
              disabled={!canEdit}
              aria-describedby={canEdit ? undefined : disabledReasonId}
              onClick={start}
            >
              {copy.editMeaning}
            </Button>
          ) : null
        }
      >
        <div className={styles.stack}>
          {problem ? <ProblemAlert problem={problem} context="action" /> : null}
          {open ? <p className={styles.note}>{copy.meaningNote}</p> : null}
          <Facts
            rows={[
              [copy.name, detail.meaning?.name ?? copy.notSet],
              [
                copy.definition,
                detail.meaning?.definition ? (
                  <span className={styles.multiline}>
                    {detail.meaning.definition}
                  </span>
                ) : (
                  copy.notSet
                ),
              ],
              [copy.logicalType, detail.meaning?.logical_type ?? copy.notSet],
            ]}
          />
        </div>
      </Card>
    );

  return (
    <Card
      title={copy.meaningCard}
      footer={
        <div className={styles.actions}>
          <Button
            type="submit"
            form={`${id}-form`}
            variant="primary"
            size="small"
            busy={update.isPending}
            busyLabel={copy.savingMeaning}
          >
            {copy.saveMeaning}
          </Button>
          <Button
            variant="ghost"
            size="small"
            disabled={update.isPending}
            onClick={() => {
              setEditing(false);
            }}
          >
            {copy.cancelMeaning}
          </Button>
        </div>
      }
    >
      <form
        id={`${id}-form`}
        className={styles.stack}
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          save();
        }}
      >
        {problem ? <ProblemAlert problem={problem} context="action" /> : null}
        <TextField
          id={`${id}-name`}
          label={copy.name}
          optional
          autoComplete="off"
          maxLength={LIMITS.name}
          value={values.name}
          error={errors.name}
          onChange={(event) => {
            setValues((current) => ({ ...current, name: event.target.value }));
          }}
        />
        <TextareaField
          id={`${id}-definition`}
          label={copy.definition}
          optional
          rows={4}
          maxLength={LIMITS.meaning}
          value={values.definition}
          error={errors.definition}
          onChange={(event) => {
            setValues((current) => ({
              ...current,
              definition: event.target.value,
            }));
          }}
        />
        <SelectField
          id={`${id}-type`}
          label={copy.logicalType}
          optional
          placeholder={copy.logicalTypePlaceholder}
          options={LOGICAL_TYPES.map((type) => ({ value: type, label: type }))}
          value={values.logicalType}
          error={errors.logicalType}
          onChange={(event) => {
            setValues((current) => ({
              ...current,
              logicalType: event.target.value,
            }));
          }}
        />
      </form>
    </Card>
  );
}
