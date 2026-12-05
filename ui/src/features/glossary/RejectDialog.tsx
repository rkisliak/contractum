// The Reject dialog of the review page (Dialog 512, "Reject {name} {x.y}"): a required reason of
// at most 1,000 characters, focused when the dialog opens, that the proposer reads. "Reject
// proposal" is the danger confirm, "Keep proposal open" the way out. The dialog stays open with the
// refusal on failure; success toasts "Proposal rejected" and returns to the queue. The API decides
// every rejection again.
import { useId, useRef, useState } from "react";
import { mapFieldErrors } from "@/api/fieldErrors";
import type { Problem } from "@/api/problem";
import type { GlossaryProposalDetail } from "@/api/types";
import { Button } from "@/components/Button";
import { Dialog } from "@/components/Dialog";
import { TextareaField } from "@/components/form";
import { useToast } from "@/components/Toast";
import { problemOf } from "@/lib/unexpected";
import { useRejectProposal } from "./api";
import { glossaryCopy } from "./copy";
import { DecisionProblem } from "./decision";
import styles from "./ReviewPage.module.css";

const copy = glossaryCopy.review;

export const REASON_MAX = 1000;

export function RejectDialog({
  open,
  onOpenChange,
  detail,
  onRejected,
  onReload,
}: Readonly<{
  open: boolean;
  onOpenChange: (open: boolean) => void;
  detail: GlossaryProposalDetail;
  /** After the toast: back to the queue. */
  onRejected: () => void;
  /** "Reload proposal" after someone else decided it. */
  onReload: () => void;
}>) {
  const id = useId();
  const toast = useToast();
  const reject = useRejectProposal(detail.proposal.id);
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
    reject.mutate(text, {
      onSuccess: () => {
        toast({ title: copy.rejected });
        onOpenChange(false);
        onRejected();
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
      onOpenChange={onOpenChange}
      title={copy.rejectTitle(detail.proposal.name, detail.proposal.version)}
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
            {copy.keepOpen}
          </Button>
          <Button
            type="submit"
            form={`${id}-form`}
            variant="danger"
            size="small"
            busy={reject.isPending}
            busyLabel={copy.rejecting}
          >
            {copy.reject}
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
        {problem ? (
          <DecisionProblem
            problem={problem}
            verb="reject"
            onReload={() => {
              onOpenChange(false);
              onReload();
            }}
          />
        ) : null}
        <TextareaField
          ref={reasonRef}
          id={`${id}-reason`}
          label={copy.reason}
          helper={copy.reasonHelper}
          required
          rows={4}
          maxLength={REASON_MAX}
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
