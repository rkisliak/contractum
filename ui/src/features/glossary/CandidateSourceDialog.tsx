// "Upload candidate source" (Dialog 896), opened from the candidates queue. One dialog, two states.
//   Choose: the folder (only folders where the caller curates the glossary) and a catalog export,
//   CSV or JSON file. Choosing the file runs the check at once: the file's own bytes with its media
//   type as a dry run (dry_run=true), which stores nothing. A file above the upload limit is
//   refused before anything is sent, with the limit in the message.
//   Checked: "{n} rows · {a} ready · {b} rows with errors" and the Rows with errors table (Row,
//   Field, Problem: the server's fixed text, which never repeats a value from the file). "Upload"
//   is offered only when the check found no errors; it sends the same bytes with dry_run=false.
// All or nothing: a file with any row error stores nothing (422 import-invalid lists the rows
// again). Success closes the dialog with a notice that candidates appear after the next detection
// pass. The API decides who may upload and where; the folder list here only narrows the choice.
import { useId, useState } from "react";
import type { Problem } from "@/api/problem";
import type {
  GlossaryCandidateSource,
  GlossaryCandidateSourceRowError,
} from "@/api/types";
import { Alert } from "@/components/Alert";
import { Button } from "@/components/Button";
import { DataTable, type Column } from "@/components/DataTable";
import { Dialog } from "@/components/Dialog";
import { FormField, useFormFieldControl } from "@/components/form";
import { ProblemAlert } from "@/components/ProblemAlert";
import { useToast } from "@/components/Toast";
import { FolderSelect } from "@/features/folders/FolderSelect";
import { cx } from "@/lib/cx";
import { problemOf } from "@/lib/unexpected";
import { useCandidateSourceUpload, type CandidateSourceMediaType } from "./api";
import { glossaryCopy } from "./copy";
import { rowErrorsOf, useCuratableFolderIds } from "./ImportDialog";
import importStyles from "./ImportDialog.module.css";

const copy = glossaryCopy.candidateSource;

/**
 * The API's default upload cap (`DC_GLOSSARY_CANDIDATE_UPLOAD_MAX_BYTES`, 1 MiB). The browser
 * refuses a larger file before sending it; the server's cap stays the authority (413).
 */
export const MAX_SOURCE_BYTES = 1_048_576;
const MAX_SOURCE_LABEL = "1 MiB";

/** A `.json` file (or one the browser types as JSON) is sent as JSON, anything else as CSV. */
export function sourceMediaType(file: File): CandidateSourceMediaType {
  return file.name.toLowerCase().endsWith(".json") ||
    file.type === "application/json"
    ? "application/json"
    : "text/csv";
}

/** The file the check read, kept so the upload sends exactly the same bytes. */
type Checked = {
  folderId: string;
  bytes: ArrayBuffer;
  mediaType: CandidateSourceMediaType;
  result: GlossaryCandidateSource;
};

function distinctRows(items: readonly { row: number }[]): number {
  return new Set(items.map((item) => item.row)).size;
}

const ERROR_COLUMNS: Column<GlossaryCandidateSourceRowError>[] = [
  {
    id: "row",
    header: copy.row,
    rowHeader: true,
    nowrap: true,
    cell: (item) => item.row,
  },
  {
    id: "field",
    header: copy.field,
    hideBelow: 768,
    cell: (item) => item.field ?? copy.wholeRow,
  },
  {
    id: "problem",
    header: copy.problem,
    cell: (item) => (
      <div className={importStyles.problemCell}>
        <span className={importStyles.phoneField}>
          {item.field ?? copy.wholeRow}
        </span>
        {item.problem}
      </div>
    ),
  },
];

/** Rows with errors: Row | Field | Problem (the server's fixed texts only). */
function ErrorsTable({
  errors,
}: Readonly<{
  errors: readonly GlossaryCandidateSourceRowError[];
}>) {
  return (
    <DataTable
      caption={copy.errorsCaption}
      columns={ERROR_COLUMNS}
      rows={[...errors]}
      getRowId={(item) =>
        `${String(item.row)}:${item.field ?? ""}:${item.problem}`
      }
    />
  );
}

/** The native file input inside the field frame (label, helper, error, aria wiring). */
function FileControl({
  onFile,
}: Readonly<{ onFile: (file: File | null) => void }>) {
  const wiring = useFormFieldControl();
  return (
    <input
      id={wiring.id}
      type="file"
      accept=".json,.csv"
      aria-describedby={wiring["aria-describedby"]}
      aria-invalid={wiring["aria-invalid"]}
      className={cx(
        importStyles.file,
        wiring.invalid && importStyles.fileInvalid,
      )}
      onChange={(event) => {
        onFile(event.target.files?.[0] ?? null);
      }}
    />
  );
}

/** The check result once it arrives, or that the check runs. */
function checkSummary(
  result: Checked["result"] | undefined,
  busy: boolean,
  errorRows: number,
) {
  if (result)
    return (
      <p className={importStyles.summary}>
        {copy.summary(result.rows, result.ready, errorRows)}
      </p>
    );
  return busy ? <p className={importStyles.summary}>{copy.checking}</p> : null;
}

/** The server could not read the file; `detail` says why when it knows. */
function unreadableAlert(detail: string | null | undefined) {
  if (detail === undefined) return null;
  return (
    <Alert intent="danger" title={copy.unreadable}>
      {detail ? <p>{detail}</p> : null}
    </Alert>
  );
}

function sourceFooter({
  result,
  errorRows,
  busy,
  onClose,
  onChooseAnother,
  onUpload,
}: {
  result: Checked["result"] | undefined;
  errorRows: number;
  busy: boolean;
  onClose: () => void;
  onChooseAnother: () => void;
  onUpload: () => void;
}) {
  const closeButton = (
    <Button variant="ghost" size="small" disabled={busy} onClick={onClose}>
      {copy.close}
    </Button>
  );
  if (result === undefined) return closeButton;
  if (result.errors.length > 0 || result.ready === 0)
    return (
      <>
        <p className={importStyles.footerNote}>
          {result.errors.length > 0
            ? copy.fixRows(errorRows)
            : copy.nothingReady}
        </p>
        {closeButton}
        <Button variant="secondary" size="small" onClick={onChooseAnother}>
          {copy.chooseAnother}
        </Button>
      </>
    );
  return (
    <>
      {closeButton}
      <Button
        variant="primary"
        size="small"
        busy={busy}
        busyLabel={copy.uploading}
        onClick={onUpload}
      >
        {copy.upload}
      </Button>
    </>
  );
}

export function CandidateSourceDialog({
  open,
  onOpenChange,
}: Readonly<{
  open: boolean;
  onOpenChange: (open: boolean) => void;
}>) {
  const id = useId();
  const toast = useToast();
  const curatable = useCuratableFolderIds();
  const run = useCandidateSourceUpload();

  const [folderId, setFolderId] = useState("");
  // A new key empties the file input ("Choose another file").
  const [fileKey, setFileKey] = useState(0);
  const [folderError, setFolderError] = useState<string | undefined>();
  const [fileError, setFileError] = useState<string | undefined>();
  const [file, setFile] = useState<File | null>(null);
  const [checked, setChecked] = useState<Checked | null>(null);
  const [unreadable, setUnreadable] = useState<string | null | undefined>();
  const [problem, setProblem] = useState<Problem | null>(null);
  const [reading, setReading] = useState(false);

  // Opening starts fresh, with the folder preselected when there is one obvious choice.
  const [wasOpen, setWasOpen] = useState(open);
  const options = curatable === undefined ? [] : [...curatable];
  const preselect = options.length === 1 ? (options[0] ?? "") : "";
  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) {
      setFolderId(preselect);
      setFile(null);
      setFileKey((key) => key + 1);
      setFolderError(undefined);
      setFileError(undefined);
      setChecked(null);
      setUnreadable(undefined);
      setProblem(null);
    }
  }
  if (open && folderId === "" && preselect !== "" && checked === null)
    setFolderId(preselect);

  const busy = run.isPending || reading;

  function showFailure(error: unknown) {
    const found = problemOf(error);
    if (found.kind === "problem" && found.slug === "import-unreadable") {
      setUnreadable(found.detail);
      return;
    }
    setProblem(found);
  }

  async function check(folder: string, chosen: File | null) {
    setProblem(null);
    setUnreadable(undefined);
    setFolderError(folder === "" ? copy.folderRequired : undefined);
    if (chosen === null) {
      setFileError(copy.fileRequired);
      return;
    }
    // Refused before sending: the server would answer 413 for the same file.
    if (chosen.size > MAX_SOURCE_BYTES) {
      setFileError(copy.tooLarge(MAX_SOURCE_LABEL));
      return;
    }
    setFileError(undefined);
    if (folder === "") return;
    const mediaType = sourceMediaType(chosen);
    let bytes: ArrayBuffer;
    setReading(true);
    try {
      bytes = await chosen.arrayBuffer();
    } catch {
      // The browser could not read the file (moved, or changed since it was chosen).
      setUnreadable(null);
      return;
    } finally {
      setReading(false);
    }
    run.mutate(
      {
        folderId: folder,
        file: new Blob([bytes], { type: mediaType }),
        mediaType,
        dryRun: true,
      },
      {
        onSuccess: (result) => {
          setChecked({ folderId: folder, bytes, mediaType, result });
        },
        onError: showFailure,
      },
    );
  }

  function upload() {
    if (checked === null) return;
    setProblem(null);
    run.mutate(
      {
        folderId: checked.folderId,
        file: new Blob([checked.bytes], { type: checked.mediaType }),
        mediaType: checked.mediaType,
        dryRun: false,
      },
      {
        onSuccess: () => {
          toast({
            title: copy.uploaded,
            description: copy.uploadedBody,
            intent: "success",
          });
          onOpenChange(false);
        },
        onError: (error) => {
          const rows = rowErrorsOf(problemOf(error));
          // The file changed meanwhile: the upload lists the rows like a check, nothing stored.
          if (rows !== null && rows.length > 0)
            setChecked({
              ...checked,
              result: {
                ...checked.result,
                errors: rows,
                ready: Math.max(checked.result.rows - distinctRows(rows), 0),
              },
            });
          showFailure(error);
        },
      },
    );
  }

  function chooseAnother() {
    setChecked(null);
    setFile(null);
    setFileKey((key) => key + 1);
    setProblem(null);
    setUnreadable(undefined);
  }

  const result = checked?.result;
  const errorRows = result ? distinctRows(result.errors) : 0;
  const footer = sourceFooter({
    result,
    errorRows,
    busy,
    onClose: () => {
      onOpenChange(false);
    },
    onChooseAnother: chooseAnother,
    onUpload: upload,
  });

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        // A check or an upload is running: closing now would hide its result.
        if (!next && busy) return;
        onOpenChange(next);
      }}
      title={copy.title}
      description={result === undefined ? copy.intro : undefined}
      size={896}
      footer={footer}
    >
      {/* Announces the check result when it arrives, and the check while it runs. */}
      <div aria-live="polite">{checkSummary(result, busy, errorRows)}</div>
      {problem ? <ProblemAlert problem={problem} context="action" /> : null}
      {unreadableAlert(unreadable)}
      {result === undefined ? (
        <form
          id={`${id}-form`}
          className={importStyles.form}
          noValidate
          onSubmit={(event) => {
            event.preventDefault();
            void check(folderId, file);
          }}
        >
          <FolderSelect
            id={`${id}-folder`}
            label={copy.folder}
            helper={copy.folderHelper}
            error={folderError}
            controlSize="default"
            placeholder={glossaryCopy.form.scopePlaceholder}
            rootLabel={glossaryCopy.companyWide}
            filter={(folder) => curatable?.has(folder.id) ?? false}
            value={folderId}
            onChange={(next) => {
              setFolderId(next);
              if (next !== "") setFolderError(undefined);
              if (next !== "" && file !== null) void check(next, file);
            }}
          />
          <FormField
            id={`${id}-file`}
            label={copy.file}
            helper={copy.fileHelper}
            error={fileError}
          >
            <FileControl
              key={fileKey}
              onFile={(next) => {
                setFile(next);
                if (next !== null) void check(folderId, next);
              }}
            />
          </FormField>
        </form>
      ) : null}
      {result !== undefined && result.errors.length > 0 ? (
        <ErrorsTable errors={result.errors} />
      ) : null}
    </Dialog>
  );
}
