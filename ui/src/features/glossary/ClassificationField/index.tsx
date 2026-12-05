// The term form's two radio groups. ClassificationField: the four levels from Public to Restricted
// in one row where the group is wide enough (else 2 x 2), each with its one-line meaning.
// PiiField: "Yes" and "No" side by side. Both are a fieldset with a legend, native radios that
// share one name (so the arrow keys move between options), and no default: the proposer chooses
// on purpose. An error marks the group and is read with it. ChoiceFieldset is shared with the
// Approve dialog's Change type, where an option can be disabled (a minor change the server classed
// as breaking) and the helper says why.
import { CircleAlert } from "lucide-react";
import { cx } from "@/lib/cx";
import {
  CLASSIFICATION_MEANINGS,
  CLASSIFICATIONS,
  classificationLabel,
  glossaryCopy,
  type Classification,
} from "../copy";
import styles from "./ClassificationField.module.css";

export type ChoiceOption = {
  value: string;
  label: string;
  meaning?: string;
  disabled?: boolean;
};

export function ChoiceFieldset({
  id,
  legend,
  helper,
  error,
  options,
  value,
  onChange,
  layout,
}: Readonly<{
  /** The group's id; option `i` gets `{id}-{value}`, so a summary link can focus the first one. */
  id: string;
  legend: string;
  helper?: string;
  error?: string;
  options: ChoiceOption[];
  value: string;
  onChange: (value: string) => void;
  /** "levels": four classification cards; "pair": Yes and No; "split": two long labels. */
  layout: "levels" | "pair" | "split";
}>) {
  const helperId = helper ? `${id}-helper` : undefined;
  const errorId = error ? `${id}-error` : undefined;
  const describedBy =
    [helperId, errorId].filter(Boolean).join(" ") || undefined;
  return (
    <fieldset
      id={id}
      className={styles.fieldset}
      aria-describedby={describedBy}
    >
      <legend className={cx(styles.legend, error && styles.legendInvalid)}>
        {legend}
      </legend>
      <div className={cx(styles.options, styles[layout])}>
        {options.map((option) => (
          <label
            key={option.value}
            className={cx(
              styles.option,
              error && styles.optionInvalid,
              option.disabled && styles.optionDisabled,
            )}
          >
            <span className={styles.optionTitle}>
              <input
                type="radio"
                id={`${id}-${option.value}`}
                name={id}
                value={option.value}
                checked={value === option.value}
                disabled={option.disabled}
                onChange={() => {
                  onChange(option.value);
                }}
              />
              {option.label}
            </span>
            {option.meaning ? (
              <span className={styles.meaning}>{option.meaning}</span>
            ) : null}
          </label>
        ))}
      </div>
      {helper ? (
        <p id={helperId} className={styles.helper}>
          {helper}
        </p>
      ) : null}
      {error ? (
        <p id={errorId} className={styles.error} role="alert">
          <CircleAlert
            className={styles.errorIcon}
            size={16}
            strokeWidth={2}
            aria-hidden="true"
          />
          <span>{error}</span>
        </p>
      ) : null}
    </fieldset>
  );
}

export function ClassificationField({
  id,
  value,
  onChange,
  error,
}: Readonly<{
  id: string;
  /** Empty until the proposer chooses. */
  value: Classification | "";
  onChange: (value: Classification) => void;
  error?: string;
}>) {
  return (
    <ChoiceFieldset
      id={id}
      legend={glossaryCopy.form.classification}
      error={error}
      layout="levels"
      value={value}
      onChange={(next) => {
        onChange(next as Classification);
      }}
      options={CLASSIFICATIONS.map((level) => ({
        value: level,
        label: classificationLabel(level),
        meaning: CLASSIFICATION_MEANINGS[level],
      }))}
    />
  );
}

export type PiiChoice = "" | "yes" | "no";

export function PiiField({
  id,
  value,
  onChange,
  error,
}: Readonly<{
  id: string;
  value: PiiChoice;
  onChange: (value: "yes" | "no") => void;
  error?: string;
}>) {
  const copy = glossaryCopy.form;
  return (
    <ChoiceFieldset
      id={id}
      legend={copy.pii}
      helper={copy.piiHelper}
      error={error}
      layout="pair"
      value={value}
      onChange={(next) => {
        onChange(next === "yes" ? "yes" : "no");
      }}
      options={[
        { value: "yes", label: copy.yes },
        { value: "no", label: copy.no },
      ]}
    />
  );
}
