// The "Confirm still valid" dialog (Dialog 448, not destructive), the same on the term page, the
// Review overdue list and Home: "Confirm {name} is still valid?" says that no new version is
// created and names the next review date, 12 months from today (UTC), which the server sets. The
// dialog stays open with the refusal on failure; success toasts the date the server stored. The API
// decides who may confirm (the owner, a member of the owner group, a data steward of the folder or
// a Global admin).
import { useState } from "react";
import type { Problem } from "@/api/problem";
import { Button } from "@/components/Button";
import { Dialog } from "@/components/Dialog";
import { ProblemAlert } from "@/components/ProblemAlert";
import { useToast } from "@/components/Toast";
import { problemOf } from "@/lib/unexpected";
import { useConfirmTerm } from "./api";
import { inTwelveMonths } from "./ApproveDialog";
import { formatDay, glossaryCopy, todayIso } from "./copy";

const copy = glossaryCopy.confirm;

export function ConfirmValidDialog({
  open,
  onOpenChange,
  termId,
  name,
}: Readonly<{
  open: boolean;
  onOpenChange: (open: boolean) => void;
  termId: string;
  name: string;
}>) {
  const toast = useToast();
  const confirm = useConfirmTerm(termId);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [wasOpen, setWasOpen] = useState(open);
  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) setProblem(null);
  }

  function run() {
    setProblem(null);
    confirm.mutate(undefined, {
      onSuccess: (term) => {
        toast({
          title: copy.confirmed(
            name,
            formatDay(term.review_by ?? inTwelveMonths(todayIso())),
          ),
        });
        onOpenChange(false);
      },
      onError: (error) => {
        setProblem(problemOf(error));
      },
    });
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        // The confirm is running: closing now would hide its result.
        if (!next && confirm.isPending) return;
        onOpenChange(next);
      }}
      title={copy.title(name)}
      description={copy.body(formatDay(inTwelveMonths(todayIso())))}
      size={448}
      footer={
        <>
          <Button
            variant="ghost"
            size="small"
            disabled={confirm.isPending}
            onClick={() => {
              onOpenChange(false);
            }}
          >
            {copy.keep}
          </Button>
          <Button
            variant="primary"
            size="small"
            busy={confirm.isPending}
            busyLabel={copy.confirming}
            onClick={run}
          >
            {copy.action}
          </Button>
        </>
      }
    >
      {problem ? <ProblemAlert problem={problem} context="action" /> : null}
    </Dialog>
  );
}
