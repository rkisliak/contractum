// The one write-only secret control of the Mail tab. It never receives, holds after a save or
// renders a stored value: its only inputs are the server's state word ("set", "not-set",
// "unreadable") and the text the admin is typing, which lives in the parent's state (`value` and
// `onChange`) so the parent clears it after a save. No copy button, no Web Storage, no cache.
import { useId, useState } from "react";
import { CircleCheck, CircleDashed, TriangleAlert } from "lucide-react";
import type { MailSecretState } from "@/api/types";
import { Badge } from "@/components/Badge";
import { Button } from "@/components/Button";
import { PasswordField } from "@/components/form";
import { cx } from "@/lib/cx";
import { mailCopy } from "./mailCopy";
import styles from "./settings.module.css";

export type SecretSlot = "smtp_password" | "graph_client_secret";

export type SecretFieldProps = {
  /** The visible label, for example "Password" or "Client secret". */
  label: string;
  slot: SecretSlot;
  /** What the server says about the stored secret; never the secret itself. */
  serverState: MailSecretState;
  /** The draft changed the host, port, encryption, username, tenant, client id or mailbox. */
  destinationChanged: boolean;
  /** The text the admin is typing, owned by the parent. */
  value: string;
  onChange: (value: string) => void;
  /** A problem from the parent (empty replacement, or the server's 422 for this field). */
  error?: string;
};

const MAX_SECRET_BYTES = 256;
const encoder = new TextEncoder();

/** Which of the five states of the secret control applies. */
function stateOf(
  serverState: MailSecretState,
  destinationChanged: boolean,
  replacing: boolean,
): "not-set" | "set" | "replacing" | "reenter" {
  if (serverState === "not-set") return "not-set";
  if (serverState === "unreadable" || destinationChanged) return "reenter";
  return replacing ? "replacing" : "set";
}

/** The badge and helper line over the input, by the state it is in. */
function entryHints(state: "not-set" | "replacing" | "reenter") {
  if (state === "not-set") {
    return {
      badge: (
        <Badge intent="neutral" icon={CircleDashed}>
          {mailCopy.secret.notSet}
        </Badge>
      ),
      helper: mailCopy.secret.required,
    };
  }
  if (state === "reenter") {
    return {
      badge: (
        <Badge intent="warning" icon={TriangleAlert}>
          {mailCopy.secret.enterAgain}
        </Badge>
      ),
      helper: mailCopy.secret.reenter,
    };
  }
  return { badge: null, helper: undefined };
}

export function SecretField({
  label,
  slot,
  serverState,
  destinationChanged,
  value,
  onChange,
  error,
}: Readonly<SecretFieldProps>) {
  const id = useId();
  const copy = mailCopy.secret[slot];
  const [replacing, setReplacing] = useState(false);
  // Typed text keeps the field open even when Replace was never pressed (it was typed while the
  // destination differed and the destination then went back): the parent submits whatever is in
  // `value`, so it must stay visible with Keep to discard it, never hide behind the Set row.
  const state = stateOf(
    serverState,
    destinationChanged,
    replacing || value !== "",
  );
  const tooLong = encoder.encode(value).length > MAX_SECRET_BYTES;
  const problem = tooLong ? mailCopy.secret.tooLong : error;
  // The SMTP password is a password a browser may offer to save; the client secret is not.
  const autoComplete = slot === "smtp_password" ? "new-password" : "off";

  if (state === "set") {
    const helperId = `${id}-helper`;
    const labelId = `${id}-label`;
    return (
      <fieldset
        aria-labelledby={labelId}
        aria-describedby={helperId}
        className={cx(styles.fieldRow, styles.fieldset)}
      >
        <span id={labelId}>{label}</span>
        <div className={styles.fieldMeta}>
          <Badge intent="success" icon={CircleCheck}>
            {mailCopy.secret.set}
          </Badge>
          <Button
            variant="outline-neutral"
            size="small"
            onClick={() => {
              setReplacing(true);
            }}
          >
            {copy.replace}
          </Button>
        </div>
        <p id={helperId} className={styles.fieldMeta}>
          {mailCopy.secret.stored}
        </p>
      </fieldset>
    );
  }

  const { badge, helper } = entryHints(state);

  return (
    <div className={styles.fieldRow}>
      {badge}
      <PasswordField
        id={`${id}-input`}
        label={state === "replacing" ? copy.replacing : label}
        helper={helper}
        error={problem}
        autoComplete={autoComplete}
        value={value}
        onChange={(event) => {
          onChange(event.currentTarget.value);
        }}
      />
      {state === "replacing" ? (
        <div className={styles.fieldMeta}>
          <Button
            variant="ghost"
            size="small"
            onClick={() => {
              onChange("");
              setReplacing(false);
            }}
          >
            {copy.keep}
          </Button>
        </div>
      ) : null}
    </div>
  );
}
