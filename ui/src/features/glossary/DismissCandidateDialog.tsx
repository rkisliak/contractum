// "Dismiss {label}?" (Dialog 512): a required reason of 1 to 500 characters, focused when the dialog
// opens, that the other stewards read. A dismissed candidate stays dismissed, which the dialog says.
// "Dismiss candidate" is the danger confirm, "Keep candidate" the way out. Success returns to the
// queue with a notice; a refusal (409 candidate-closed) renders through ProblemAlert and refreshes
// the candidate. The API decides every dismissal again.
import { useId, useRef, useState } from "react";
import { mapFieldErrors } from "@/api/fieldErrors";
import type { Problem } from "@/api/problem";
import type { GlossaryCandidate } from "@/api/types";
import { Button } from "@/components/Button";
import { Dialog } from "@/components/Dialog";
import { TextareaField } from "@/components/form";
import { ProblemAlert } from "@/components/ProblemAlert";
import { useToast } from "@/components/Toast";
import { problemOf } from "@/lib/unexpected";
import { useDismissCandidate } from "./api";
import { glossaryCopy } from "./copy";
import styles from "./Candidates.module.css";

const copy = glossaryCopy.candidateActions;

/** The API's limit on the dismissal reason. */
export const DISMISS_REASON_MAX = 500;

export function DismissCandidateDialog({
  open,
  onOpenChange,
  detail,
  onDismissed,
}: Readonly<{
  open: boolean;
  onOpenChange: (open: boolean) => void;
  detail: GlossaryCandidate;
  /** After the notice: back to the queue. */
  onDismissed: () => void;
}>) {
  const id = useId();
  const toast = useToast();
  const dismiss = useDismissCandidate(detail.id);
  const reasonRef = useRef<HTMLTextAreaElement>(null);
  const [reason, setReason] = useState("");
  const [reasonError, setReasonError] = useState<string | undefined>();
  const [problem, setProblem] = useState<Problem | null>(null);
  const [wasOpen, setWasOpen] = useState(open);
  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) {
      setReason("");
      setReasonError(undefined);
      setProblem(null);
    }
  }

  function submit() {
    const text = reason.trim();
    if (text === "") {
      setReasonError(copy.reasonRequired);
      reasonRef.current?.focus();
      return;
    }
    setReasonError(undefined);
    setProblem(null);
    dismiss.mutate(text, {
      onSuccess: () => {
        toast({ title: copy.dismissed(detail.label) });
        onOpenChange(false);
        onDismissed();
      },
      onError: (error) => {
        const found = problemOf(error);
        const mapped = mapFieldErrors(found, { "/body/reason": "reason" });
        if (mapped.fieldErrors.reason !== undefined) {
          setReasonError(mapped.fieldErrors.reason);
          if (mapped.unmapped.length === 0) return;
        }
        setProblem(found);
      },
    });
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next && dismiss.isPending) return;
        onOpenChange(next);
      }}
      title={copy.dismissTitle(detail.label)}
      description={copy.dismissIntro}
      size={512}
      initialFocus={reasonRef}
      footer={
        <>
          <Button
            variant="ghost"
            size="small"
            disabled={dismiss.isPending}
            onClick={() => {
              onOpenChange(false);
            }}
          >
            {copy.keepCandidate}
          </Button>
          <Button
            type="submit"
            form={`${id}-form`}
            variant="danger"
            size="small"
            busy={dismiss.isPending}
            busyLabel={copy.dismissing}
          >
            {copy.dismissConfirm}
          </Button>
        </>
      }
    >
      <form
        id={`${id}-form`}
        className={styles.stack}
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          submit();
        }}
      >
        {problem ? <ProblemAlert problem={problem} context="action" /> : null}
        <TextareaField
          ref={reasonRef}
          id={`${id}-reason`}
          label={copy.reason}
          helper={copy.reasonHelper}
          required
          rows={4}
          maxLength={DISMISS_REASON_MAX}
          value={reason}
          error={reasonError}
          onChange={(event) => {
            setReason(event.target.value);
          }}
        />
      </form>
    </Dialog>
  );
}
