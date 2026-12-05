// What a refused decision means for the reviewer, shared by the Approve and Reject dialogs. The
// API re-checks every decision; these answers turn its fixed refusals into the approved copy: a
// token instead of an interactive sign-in, a proposal someone else already decided (with "Reload
// proposal"), the reviewer's own proposal and a lower classification. Anything else is the
// ProblemAlert of the answer.
import type { Problem } from "@/api/problem";
import { Alert } from "@/components/Alert";
import { Button } from "@/components/Button";
import { ProblemAlert } from "@/components/ProblemAlert";
import { glossaryCopy } from "./copy";

const copy = glossaryCopy.review;

export type DecisionVerb = "approve" | "reject";

/** The fixed copy for a refusal, or null when the problem renders as it came. */
export function refusalText(
  problem: Problem,
  verb: DecisionVerb,
): string | null {
  if (problem.kind !== "problem") return null;
  if (problem.status === 403 && problem.slug === "interactive-session-required")
    return verb === "approve" ? copy.tokenApprove : copy.tokenReject;
  if (problem.status === 409 && problem.slug === "term-proposal-decided")
    return copy.alreadyDecided;
  if (problem.status === 403 && problem.slug === "self-approval-refused")
    return copy.ownBlocked;
  if (
    problem.status === 403 &&
    problem.slug === "classification-downgrade-refused"
  )
    return copy.downgradeBlocked;
  return null;
}

/** A failed decision inside its dialog: the fixed copy, or the problem itself. */
export function DecisionProblem({
  problem,
  verb,
  onReload,
}: Readonly<{
  problem: Problem;
  verb: DecisionVerb;
  /** Closes the dialog and reads the proposal again ("Reload proposal"). */
  onReload: () => void;
}>) {
  const text = refusalText(problem, verb);
  if (text === null) return <ProblemAlert problem={problem} />;
  const decided =
    problem.kind === "problem" && problem.slug === "term-proposal-decided";
  return (
    <Alert
      intent={decided ? "warning" : "danger"}
      action={
        decided ? (
          <Button variant="outline-neutral" size="small" onClick={onReload}>
            {copy.reload}
          </Button>
        ) : undefined
      }
    >
      {text}
    </Alert>
  );
}
