// TokenListField (UI-SPEC "TokenListField"): a text input that turns Enter or a comma into a
// removable chip, for short lists such as synonyms, examples and allowed values. Backspace in the
// empty input removes the last chip, and each chip has an IconButton "Remove {value}". Leaving the
// input adds what was typed, so a value is never lost on submit. The chips are a list named by the
// field label, below the input, and every add or remove is announced in a polite live region
// ("Added synonym client"). `monospace` draws the input and the chips in the code font, for real
// values. `TokenChips` is the chip list alone, for a picker that adds chips its own way.
//
// A new chip row moves the content below it. When the input is left with a pointer (pressing
// another control), the chip is added only after that press ends, so the click still lands on
// what was under the pointer; leaving with the keyboard adds it at once.

/** Whether a pointer is pressed now, shared by every TokenListField on the page. */
const pointer = { down: false, listeners: 0 };
const onPointerDown = () => {
  pointer.down = true;
};
const onPointerUp = () => {
  pointer.down = false;
};

function usePointerTracking() {
  useEffect(() => {
    if (pointer.listeners === 0) {
      document.addEventListener("pointerdown", onPointerDown, true);
      document.addEventListener("pointerup", onPointerUp, true);
      document.addEventListener("pointercancel", onPointerUp, true);
    }
    pointer.listeners += 1;
    return () => {
      pointer.listeners -= 1;
      if (pointer.listeners === 0) {
        pointer.down = false;
        document.removeEventListener("pointerdown", onPointerDown, true);
        document.removeEventListener("pointerup", onPointerUp, true);
        document.removeEventListener("pointercancel", onPointerUp, true);
      }
    };
  }, []);
}
import { X } from "lucide-react";
import {
  useEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type RefObject,
} from "react";
import { IconButton } from "@/components/Button";
import { cx } from "@/lib/cx";
import { FormField, useFormFieldControl } from "./FormField";
import { FieldShell } from "./TextField";
import formStyles from "./form.module.css";
import styles from "./TokenListField.module.css";

export type TokenChip = { key: string; label: string };

/** The chip list: one chip per value with its remove button. Renders nothing for no values. */
export function TokenChips({
  label,
  chips,
  monospace = false,
  onRemove,
}: Readonly<{
  /** The list's accessible name: the field label. */
  label: string;
  chips: readonly TokenChip[];
  monospace?: boolean;
  onRemove: (chip: TokenChip) => void;
}>) {
  if (chips.length === 0) return null;
  return (
    <ul className={styles.chips} aria-label={label}>
      {chips.map((chip) => (
        <li key={chip.key} className={styles.chip}>
          <span className={cx(styles.chipLabel, monospace && styles.mono)}>
            {chip.label}
          </span>
          <IconButton
            icon={X}
            size={24}
            aria-label={`Remove ${chip.label}`}
            className={styles.remove}
            onClick={() => {
              onRemove(chip);
            }}
          />
        </li>
      ))}
    </ul>
  );
}

export type TokenListFieldProps = {
  id: string;
  label: string;
  helper?: string;
  /** An error from outside (a failed submit or the server); shown before the field's own. */
  error?: string;
  optional?: boolean;
  values: readonly string[];
  onChange: (values: string[]) => void;
  /** The noun of one value in announcements: "synonym" reads "Added synonym client". */
  itemLabel: string;
  monospace?: boolean;
  /** At most this many values. */
  max?: number;
  /** At most this many characters per value. */
  maxLength?: number;
  /** Trim each value before it is added (default true). */
  trim?: boolean;
  /** A message when a value may not be added (for example the name rule), else undefined. */
  validate?: (value: string) => string | undefined;
  /** Messages for duplicates and the limits. */
  messages: {
    duplicate: (value: string) => string;
    tooMany: (max: number) => string;
  };
};

function TokenInput({
  draft,
  setDraft,
  onKeyDown,
  onBlur,
  onPaste,
  monospace,
  maxLength,
  inputRef,
}: Readonly<{
  draft: string;
  setDraft: (value: string) => void;
  onKeyDown: (event: KeyboardEvent<HTMLInputElement>) => void;
  onBlur: () => void;
  onPaste: (text: string) => boolean;
  monospace: boolean;
  maxLength: number | undefined;
  inputRef: RefObject<HTMLInputElement | null>;
}>) {
  const wiring = useFormFieldControl();
  return (
    <FieldShell>
      <input
        ref={inputRef}
        type="text"
        id={wiring.id}
        aria-describedby={wiring["aria-describedby"]}
        aria-invalid={wiring["aria-invalid"]}
        autoComplete="off"
        spellCheck={!monospace}
        maxLength={maxLength}
        value={draft}
        className={cx(formStyles.input, monospace && formStyles.mono)}
        onChange={(event) => {
          setDraft(event.target.value);
        }}
        onKeyDown={onKeyDown}
        onBlur={onBlur}
        onPaste={(event) => {
          if (onPaste(event.clipboardData.getData("text"))) {
            event.preventDefault();
          }
        }}
      />
    </FieldShell>
  );
}

type TakeRules = Pick<TokenListFieldProps, "max" | "validate" | "messages"> & {
  trim: boolean;
};

function refusalFor(
  value: string,
  taken: string[],
  { max, validate, messages }: TakeRules,
): string | undefined {
  if (taken.includes(value)) return messages.duplicate(value);
  if (max !== undefined && taken.length >= max) return messages.tooMany(max);
  return validate?.(value);
}

/** The candidates accepted in order, up to the first refusal and what stays typed after it. */
function takeTokens(
  values: readonly string[],
  candidates: string[],
  rules: TakeRules,
) {
  const next = [...values];
  const added: string[] = [];
  for (const [index, raw] of candidates.entries()) {
    const value = rules.trim ? raw.trim() : raw;
    if (value === "") continue;
    const message = refusalFor(value, next, rules);
    if (message !== undefined) {
      const rest = candidates.slice(index).join(",");
      return { next, added, refused: { message, rest } };
    }
    next.push(value);
    added.push(value);
  }
  return { next, added, refused: undefined };
}

export function TokenListField({
  id,
  label,
  helper,
  error,
  optional,
  values,
  onChange,
  itemLabel,
  monospace = false,
  max,
  maxLength,
  trim = true,
  validate,
  messages,
}: Readonly<TokenListFieldProps>) {
  const [draft, setDraft] = useState("");
  const [own, setOwn] = useState<string | undefined>(undefined);
  const [announcement, setAnnouncement] = useState("");
  const inputRef = useRef<HTMLInputElement>(null);
  usePointerTracking();

  /** Adds the values in order and stops at the first refusal, which stays typed with its message. */
  function add(candidates: string[]): void {
    const { next, added, refused } = takeTokens(values, candidates, {
      trim,
      max,
      validate,
      messages,
    });
    setOwn(refused?.message);
    // The refused value and any after it stay typed, so nothing pasted is lost.
    setDraft(refused?.rest ?? "");
    if (added.length > 0) {
      onChange(next);
      setAnnouncement(`Added ${itemLabel} ${added.join(", ")}`);
    }
  }

  function remove(value: string) {
    onChange(values.filter((item) => item !== value));
    setAnnouncement(`Removed ${itemLabel} ${value}`);
    setOwn(undefined);
  }

  function onKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === "Enter" || event.key === ",") {
      // Enter must never submit the surrounding form; a comma separates values.
      event.preventDefault();
      add([draft]);
      return;
    }
    if (event.key === "Backspace" && draft === "" && values.length > 0) {
      event.preventDefault();
      const last = values.at(-1);
      if (last !== undefined) remove(last);
    }
  }

  return (
    <FormField
      id={id}
      label={label}
      helper={helper}
      error={error ?? own}
      optional={optional}
    >
      <TokenInput
        draft={draft}
        setDraft={(value) => {
          setDraft(value);
          if (own !== undefined) setOwn(undefined);
        }}
        onKeyDown={onKeyDown}
        onBlur={() => {
          if (draft.trim() === "") return;
          const typed = draft;
          if (!pointer.down) {
            add([typed]);
            return;
          }
          // After the press (and its click) ends, so the chip row moves nothing under it.
          window.addEventListener(
            "pointerup",
            () => {
              window.setTimeout(() => {
                add([typed]);
              }, 0);
            },
            { once: true },
          );
        }}
        onPaste={(text) => {
          // A pasted list with commas or line breaks becomes one chip per value.
          if (!/[,\n]/.test(text)) return false;
          add(text.split(/[,\n]/));
          return true;
        }}
        monospace={monospace}
        maxLength={maxLength}
        inputRef={inputRef}
      />
      <TokenChips
        label={label}
        chips={values.map((value) => ({ key: value, label: value }))}
        monospace={monospace}
        onRemove={(chip) => {
          remove(chip.key);
          inputRef.current?.focus();
        }}
      />
      <span className={styles.live} aria-live="polite" role="status">
        {announcement}
      </span>
    </FormField>
  );
}
