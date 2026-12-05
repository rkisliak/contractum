// "Add abbreviation" (Dialog 448): a short form as it appears in column names (1 to 12 lowercase
// letters or digits) and the one word it stands for, added to the selected Organization's list.
// Both are checked here first; a short form already in the built-in list or the Organization's
// list (409 abbreviation-exists) is shown on the Abbreviation field. The dialog stays open with the
// refusal on any other failure; success toasts "Abbreviation added". The API decides who may add.
import { useId, useRef, useState } from "react";
import type { Problem } from "@/api/problem";
import { Button } from "@/components/Button";
import { Dialog } from "@/components/Dialog";
import { TextField } from "@/components/form";
import { ProblemAlert } from "@/components/ProblemAlert";
import { useToast } from "@/components/Toast";
import { problemOf } from "@/lib/unexpected";
import { useAddAbbreviation } from "./api";
import { glossaryCopy } from "./copy";
import styles from "./glossary.module.css";

const copy = glossaryCopy.abbreviations;

const ABBR = /^[a-z0-9]{1,12}$/;
const WORD = /^[\p{L}\p{N}]{1,64}$/u;
export const ABBR_MAX = 12;
export const EXPANSION_MAX = 64;

type FieldErrors = { abbr?: string; expansion?: string };

/** The field problems of the two values, or none (the server checks them again). */
export function abbreviationErrors(
  abbr: string,
  expansion: string,
): FieldErrors {
  const errors: FieldErrors = {};
  if (!ABBR.test(abbr)) errors.abbr = copy.abbrInvalid;
  if (!WORD.test(expansion)) errors.expansion = copy.expansionInvalid;
  else if (expansion.toLowerCase() === abbr)
    errors.expansion = copy.expansionSame;
  return errors;
}

export function AddAbbreviationDialog({
  open,
  onOpenChange,
  organizationId,
  organizationName,
}: Readonly<{
  open: boolean;
  onOpenChange: (open: boolean) => void;
  organizationId: string;
  organizationName: string;
}>) {
  const id = useId();
  const toast = useToast();
  const add = useAddAbbreviation(organizationId);
  const abbrRef = useRef<HTMLInputElement>(null);
  const expansionRef = useRef<HTMLInputElement>(null);
  const [abbr, setAbbr] = useState("");
  const [expansion, setExpansion] = useState("");
  const [errors, setErrors] = useState<FieldErrors>({});
  const [problem, setProblem] = useState<Problem | null>(null);
  const [wasOpen, setWasOpen] = useState(open);
  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) {
      setAbbr("");
      setExpansion("");
      setErrors({});
      setProblem(null);
    }
  }

  function submit() {
    setProblem(null);
    const value = { abbr: abbr.trim(), expansion: expansion.trim() };
    const found = abbreviationErrors(value.abbr, value.expansion);
    setErrors(found);
    if (found.abbr) {
      abbrRef.current?.focus();
      return;
    }
    if (found.expansion) {
      expansionRef.current?.focus();
      return;
    }
    add.mutate(value, {
      onSuccess: () => {
        toast({ title: copy.added });
        onOpenChange(false);
      },
      onError: (error) => {
        const refused = problemOf(error);
        if (
          refused.kind === "problem" &&
          refused.slug === "abbreviation-exists"
        ) {
          setErrors({ abbr: copy.abbrTaken });
          abbrRef.current?.focus();
          return;
        }
        // A field the server refuses gets this dialog's own words, never the validator's text.
        const pointers =
          refused.kind === "problem"
            ? refused.errors.map((entry) => entry.pointer)
            : [];
        const mapped: FieldErrors = {
          ...(pointers.includes("/body/abbr")
            ? { abbr: copy.abbrInvalid }
            : {}),
          ...(pointers.includes("/body/expansion")
            ? { expansion: copy.expansionInvalid }
            : {}),
        };
        if (mapped.abbr !== undefined || mapped.expansion !== undefined) {
          setErrors(mapped);
          return;
        }
        setProblem(refused);
      },
    });
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        // The add is running: closing now would hide its result.
        if (!next && add.isPending) return;
        onOpenChange(next);
      }}
      title={copy.add}
      description={copy.addFor(organizationName)}
      size={448}
      initialFocus={abbrRef}
      footer={
        <>
          <Button
            variant="ghost"
            size="small"
            disabled={add.isPending}
            onClick={() => {
              onOpenChange(false);
            }}
          >
            {copy.keepClosed}
          </Button>
          <Button
            type="submit"
            form={`${id}-form`}
            variant="primary"
            size="small"
            busy={add.isPending}
            busyLabel={copy.adding}
          >
            {copy.add}
          </Button>
        </>
      }
    >
      <form
        id={`${id}-form`}
        className={styles.dialogForm}
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          submit();
        }}
      >
        {problem ? <ProblemAlert problem={problem} context="action" /> : null}
        <TextField
          ref={abbrRef}
          id={`${id}-abbr`}
          label={copy.abbrLabel}
          helper={copy.abbrHelper}
          required
          autoComplete="off"
          spellCheck={false}
          autoCapitalize="none"
          maxLength={ABBR_MAX}
          value={abbr}
          error={errors.abbr}
          onChange={(event) => {
            setAbbr(event.target.value);
          }}
        />
        <TextField
          ref={expansionRef}
          id={`${id}-expansion`}
          label={copy.expansionLabel}
          helper={copy.expansionHelper}
          required
          autoComplete="off"
          maxLength={EXPANSION_MAX}
          value={expansion}
          error={errors.expansion}
          onChange={(event) => {
            setExpansion(event.target.value);
          }}
        />
      </form>
    </Dialog>
  );
}
