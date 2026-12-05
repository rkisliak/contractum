// "Merge {label} into another candidate" (Dialog 512): a search of the other open candidates of the
// same Organization (the list route, `state=open&q=`, the candidate itself left out), one pick,
// then "Merge". The target takes the columns and the steward lands on its page; this candidate
// closes. A refusal (422 candidate-merge-refused, 409 candidate-closed) renders through
// ProblemAlert and refreshes the candidate. The API decides every merge again.
import { useNavigate } from "@tanstack/react-router";
import { useId, useState } from "react";
import type { Problem } from "@/api/problem";
import type { GlossaryCandidate } from "@/api/types";
import { Button } from "@/components/Button";
import { Combobox, type ComboboxOption } from "@/components/Combobox";
import { Dialog } from "@/components/Dialog";
import { ProblemAlert } from "@/components/ProblemAlert";
import { useToast } from "@/components/Toast";
import { problemOf } from "@/lib/unexpected";
import { useCandidateList, useMergeCandidate } from "./api";
import { glossaryCopy } from "./copy";
import { MAX_CANDIDATE_SEARCH } from "./CandidatesPage";
import { useDebouncedValue } from "./TermForm";
import styles from "./Candidates.module.css";

const copy = glossaryCopy.candidateActions;
const SEARCH_DEBOUNCE_MS = 300;

export function MergeCandidateDialog({
  open,
  onOpenChange,
  detail,
}: Readonly<{
  open: boolean;
  onOpenChange: (open: boolean) => void;
  detail: GlossaryCandidate;
}>) {
  const id = useId();
  const toast = useToast();
  const navigate = useNavigate();
  const merge = useMergeCandidate(detail.id);
  const [text, setText] = useState("");
  const [picked, setPicked] = useState<ComboboxOption | null>(null);
  const [pickError, setPickError] = useState<string | undefined>();
  const [problem, setProblem] = useState<Problem | null>(null);
  const [wasOpen, setWasOpen] = useState(open);
  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) {
      setText("");
      setPicked(null);
      setPickError(undefined);
      setProblem(null);
    }
  }

  const q = useDebouncedValue(text.trim(), SEARCH_DEBOUNCE_MS);
  // Asked per Organization: other Organizations' candidates must not fill the page.
  const list = useCandidateList(
    {
      state: "open",
      partitionFolderId: detail.partition_folder_id,
      ...(q === "" ? {} : { q }),
    },
    open,
  );
  const options: ComboboxOption[] = list.rows
    .filter((row) => row.id !== detail.id)
    .map((row) => ({
      key: row.id,
      label: row.label,
      ...(row.logical_type === null ? {} : { detail: row.logical_type }),
    }));
  let status = null;
  if (list.isPending || q !== text.trim())
    status = { text: copy.mergeSearching, busy: true };
  else if (options.length === 0) status = { text: copy.mergeNoMatch };

  function submit() {
    if (picked === null) {
      setPickError(copy.mergeRequired);
      return;
    }
    setProblem(null);
    merge.mutate(picked.key, {
      onSuccess: (target) => {
        toast({ title: copy.merged(target.label), intent: "success" });
        onOpenChange(false);
        void navigate({
          to: "/glossary/candidates/$candidateId",
          params: { candidateId: target.id },
        });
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
        if (!next && merge.isPending) return;
        onOpenChange(next);
      }}
      title={copy.mergeTitle(detail.label)}
      description={copy.mergeIntro}
      size={512}
      footer={
        <>
          <Button
            variant="ghost"
            size="small"
            disabled={merge.isPending}
            onClick={() => {
              onOpenChange(false);
            }}
          >
            {copy.keepCandidate}
          </Button>
          <Button
            type="submit"
            form={`${id}-form`}
            variant="primary"
            size="small"
            busy={merge.isPending}
            busyLabel={copy.merging}
          >
            {copy.mergeConfirm}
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
        <Combobox
          id={`${id}-target`}
          label={copy.mergeSearch}
          helper={copy.mergeHelper}
          listLabel={copy.mergeResults}
          controlSize="default"
          maxLength={MAX_CANDIDATE_SEARCH}
          value={text}
          error={pickError}
          options={options}
          status={status}
          selectedKey={picked?.key ?? null}
          onValueChange={(next) => {
            setText(next);
            if (picked !== null && next !== picked.label) setPicked(null);
          }}
          onSelect={(option) => {
            setPicked(option);
            setText(option.label);
            setPickError(undefined);
          }}
          onClear={() => {
            setPicked(null);
            setText("");
          }}
        />
      </form>
    </Dialog>
  );
}
