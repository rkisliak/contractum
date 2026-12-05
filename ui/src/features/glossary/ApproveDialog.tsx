// The Approve dialog of the review page (Dialog 512, "Approve {name} {x.y}"). A change offers the
// change type, preselected with the server's verdict: a breaking change cannot be lowered to
// minor, so that option is disabled and the helper says why ("You can raise a change to breaking,
// never lower it."). A new term has no change type: its first approval is 1.0. "Review by" is a
// required date, today plus 12 months by default and never in the past. A flagged approval (the
// Global admin's own proposal or a lower classification) repeats the flag and the primary reads
// "Approve and flag". The impact preview (contracts the approver can see that the change affects)
// loads when the dialog opens and never holds Approve back. The dialog stays open with the refusal on failure; success toasts
// "{name} {version} approved" and returns to the queue. The API decides every approval again.
import { useId, useState } from "react";
import { mapFieldErrors } from "@/api/fieldErrors";
import type { Problem } from "@/api/problem";
import type { GlossaryProposalDetail } from "@/api/types";
import { Alert } from "@/components/Alert";
import { Button } from "@/components/Button";
import { Dialog } from "@/components/Dialog";
import { TextField } from "@/components/form";
import { useToast } from "@/components/Toast";
import { problemOf } from "@/lib/unexpected";
import { useApproveProposal } from "./api";
import { ChoiceFieldset } from "./ClassificationField";
import { breakingReasons, glossaryCopy, todayIso } from "./copy";
import { DecisionProblem } from "./decision";
import { ImpactPreview } from "./ImpactPreview";
import styles from "./ReviewPage.module.css";

const copy = glossaryCopy.review;

type ChangeType = "minor" | "breaking";

/** A date 12 months after `today` (YYYY-MM-DD); 29 February becomes 28 February. */
export function inTwelveMonths(today: string): string {
  const [year = "1970", month = "01", day = "01"] = today.split("-");
  const next = String(Number(year) + 1).padStart(4, "0");
  return `${next}-${month}-${month === "02" && day === "29" ? "28" : day}`;
}

/** The versions a change would get as a minor and as a breaking change. */
export function nextVersions(detail: GlossaryProposalDetail): {
  minor: string;
  breaking: string;
} {
  const from = detail.base ?? detail.proposal;
  return {
    minor: `${String(from.major)}.${String(from.minor + 1)}`,
    breaking: `${String(from.major + 1)}.0`,
  };
}

export function ApproveDialog({
  open,
  onOpenChange,
  detail,
  onApproved,
  onReload,
}: Readonly<{
  open: boolean;
  onOpenChange: (open: boolean) => void;
  detail: GlossaryProposalDetail;
  /** After the toast: back to the queue. */
  onApproved: () => void;
  /** "Reload proposal" after someone else decided it. */
  onReload: () => void;
}>) {
  const id = useId();
  const toast = useToast();
  const approve = useApproveProposal(detail.proposal.id);
  const proposal = detail.proposal;
  const isNew = detail.computed_change === "new";
  const floor: ChangeType =
    detail.computed_change === "breaking" ? "breaking" : "minor";
  const flagged = detail.flags.own || detail.flags.classification_lowered;
  const today = todayIso();

  const [changeType, setChangeType] = useState<ChangeType>(floor);
  const [reviewBy, setReviewBy] = useState(() => inTwelveMonths(today));
  const [reviewByError, setReviewByError] = useState<string | undefined>();
  const [problem, setProblem] = useState<Problem | null>(null);
  // Every opening starts from the server's verdict and the default date.
  const [wasOpen, setWasOpen] = useState(open);
  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) {
      setChangeType(floor);
      setReviewBy(inTwelveMonths(today));
      setReviewByError(undefined);
      setProblem(null);
    }
  }

  const versions = nextVersions(detail);
  const reasons = breakingReasons(proposal.reason_codes);

  function submit() {
    if (reviewBy === "") {
      setReviewByError(copy.reviewByRequired);
      return;
    }
    if (reviewBy < today) {
      setReviewByError(copy.reviewByPast);
      return;
    }
    setReviewByError(undefined);
    setProblem(null);
    approve.mutate(
      { review_by: reviewBy, ...(isNew ? {} : { change_type: changeType }) },
      {
        onSuccess: (term) => {
          const version =
            term.current_version?.version ??
            (isNew ? "1.0" : versions[changeType]);
          toast({ title: copy.approved(term.name, version) });
          onOpenChange(false);
          onApproved();
        },
        onError: (error) => {
          const found = problemOf(error);
          const mapped = mapFieldErrors(found, {
            "/body/review_by": "reviewBy",
          });
          if (mapped.fieldErrors.reviewBy !== undefined) {
            setReviewByError(mapped.fieldErrors.reviewBy);
            if (mapped.unmapped.length === 0) return;
          }
          setProblem(found);
        },
      },
    );
  }

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title={copy.approveTitle(proposal.name, proposal.version)}
      size={512}
      footer={
        <>
          <Button
            variant="ghost"
            size="small"
            onClick={() => {
              onOpenChange(false);
            }}
          >
            {copy.keepReviewing}
          </Button>
          <Button
            type="submit"
            form={`${id}-form`}
            variant="primary"
            size="small"
            busy={approve.isPending}
            busyLabel={copy.approving}
          >
            {flagged ? copy.approveFlagged : copy.approve}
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
            verb="approve"
            onReload={() => {
              onOpenChange(false);
              onReload();
            }}
          />
        ) : null}
        {isNew ? null : (
          <ChoiceFieldset
            id={`${id}-change`}
            legend={copy.changeType}
            layout="split"
            value={changeType}
            onChange={(next) => {
              setChangeType(next === "breaking" ? "breaking" : "minor");
            }}
            helper={
              floor === "breaking" ? copy.breakingNote(reasons) : undefined
            }
            options={[
              {
                value: "minor",
                label: copy.minorOption(versions.minor),
                disabled: floor === "breaking",
              },
              {
                value: "breaking",
                label: copy.breakingOption(versions.breaking),
              },
            ]}
          />
        )}
        <TextField
          id={`${id}-review-by`}
          label={copy.reviewBy}
          helper={copy.reviewByHelper}
          type="date"
          autoComplete="off"
          required
          min={today}
          value={reviewBy}
          error={reviewByError}
          onChange={(event) => {
            setReviewBy(event.target.value);
          }}
        />
        {flagged ? <Alert intent="warning">{copy.flagged}</Alert> : null}
        <ImpactPreview versionId={proposal.id} open={open} />
      </form>
    </Dialog>
  );
}
