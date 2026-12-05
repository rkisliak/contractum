// The draft editor's "Mark intentionally not bound" action (MAND-04) on a glossary-binding-required
// or glossary-binding-suggested finding. It asks for a reason, then inserts the opt-out custom
// property into the column with one byte-faithful edit that the editor applies as one undo step.
// Nothing is saved: the author saves the draft, and the server decides what still blocks.
import { useId, useRef, useState, type ReactNode } from "react";
import { Alert } from "@/components/Alert";
import { Button } from "@/components/Button";
import { Dialog } from "@/components/Dialog";
import { TextareaField } from "@/components/form";
import { useToast } from "@/components/Toast";
import type { UnifiedFinding } from "@/features/contracts/report";
import type { DocumentLanguage } from "@/features/editor/pointerMap";
import { meaningCopy } from "../meaningCopy";
import { isEditRefusal, type TextEdit } from "./columnEdit";
import { OPT_OUT_REASON_MAX, offersOptOut, optOutEdit } from "./optOut";
import styles from "../ReviewPage.module.css";

const copy = meaningCopy.optOut;

function OptOutDialog({
  pointer,
  onOpenChange,
  onConfirm,
}: Readonly<{
  pointer: string | null;
  onOpenChange: (open: boolean) => void;
  /** Returns false when the edit was refused (the dialog then says so and stays open). */
  onConfirm: (pointer: string, reason: string) => boolean;
}>) {
  const id = useId();
  const reasonRef = useRef<HTMLTextAreaElement>(null);
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | undefined>();
  const [refused, setRefused] = useState(false);
  const [shown, setShown] = useState(pointer);
  if (pointer !== shown) {
    setShown(pointer);
    setReason("");
    setError(undefined);
    setRefused(false);
  }

  return (
    <Dialog
      open={pointer !== null}
      onOpenChange={onOpenChange}
      title={copy.title}
      size={512}
      initialFocus={reasonRef}
      footer={
        <>
          <Button
            variant="ghost"
            size="small"
            onClick={() => {
              onOpenChange(false);
            }}
          >
            {copy.cancel}
          </Button>
          <Button
            type="submit"
            form={`${id}-form`}
            variant="primary"
            size="small"
          >
            {copy.confirm}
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
          if (pointer === null) return;
          if (reason.trim() === "") {
            setError(copy.reasonRequired);
            reasonRef.current?.focus();
            return;
          }
          setError(undefined);
          setRefused(!onConfirm(pointer, reason));
        }}
      >
        <p>{copy.intro}</p>
        {refused ? <Alert intent="danger">{copy.refused}</Alert> : null}
        <TextareaField
          ref={reasonRef}
          id={`${id}-reason`}
          label={copy.reason}
          helper={copy.reasonHelper}
          required
          rows={3}
          maxLength={OPT_OUT_REASON_MAX}
          value={reason}
          error={error}
          onChange={(event) => {
            setReason(event.target.value);
          }}
        />
      </form>
    </Dialog>
  );
}

/**
 * The row action and its dialog for the findings panel. `text` and `language` are the current
 * buffer; the action is offered only while the findings belong to it (not stale) and the draft is
 * editable.
 */
export function useOptOutAction({
  text,
  language,
  enabled,
  applyEdit,
}: {
  text: string;
  language: DocumentLanguage;
  enabled: boolean;
  applyEdit: (edit: TextEdit) => void;
}): { action: (finding: UnifiedFinding) => ReactNode; dialog: ReactNode } {
  const toast = useToast();
  const [pointer, setPointer] = useState<string | null>(null);
  const action = (finding: UnifiedFinding) =>
    enabled && offersOptOut(finding) ? (
      <Button
        variant="ghost"
        size="small"
        onClick={() => {
          setPointer(finding.pointer);
        }}
      >
        {copy.action}
      </Button>
    ) : null;
  const dialog = (
    <OptOutDialog
      pointer={pointer}
      onOpenChange={(open) => {
        if (!open) setPointer(null);
      }}
      onConfirm={(at, reason) => {
        const edit = optOutEdit(text, language, at, reason);
        if (isEditRefusal(edit)) return false;
        applyEdit(edit);
        setPointer(null);
        toast({ title: copy.done });
        return true;
      }}
    />
  );
  return { action, dialog };
}
