// "Import terms" (Dialog 896): everything happens in this one dialog, in two states.
//   Choose: the scope folder (only folders where the caller curates the glossary), a CSV or JSON
//   file and two template links generated in the browser. "Check file" sends the file's own bytes
//   with its media type as a dry run, which writes nothing.
//   Checked: "{a} rows ready · {b} rows with errors · {c} rows with warnings", the Rows with errors
//   table (Row, Term name, Field, Problem: the problem is the server's fixed text, which never
//   repeats a value from the file; the name comes from the file the browser holds) and the Rows
//   with warnings table (near-duplicates). "Import {a} terms" is offered only when the check found
//   no errors; with errors the footer says to fix the rows and offers "Choose another file".
// All or nothing: the import sends the same bytes again, and a file with any row error imports
// nothing (422 import-invalid lists the rows again). Success toasts and opens My proposals. The
// API decides who may import and where; the folder list here only narrows the choice.
import { useNavigate } from "@tanstack/react-router";
import { Download } from "lucide-react";
import { useId, useState } from "react";
import type { Problem } from "@/api/problem";
import type {
  GlossaryImport,
  GlossaryImportRowError,
  GlossaryImportWarning,
} from "@/api/types";
import { Alert } from "@/components/Alert";
import { Button } from "@/components/Button";
import { DataTable, type Column } from "@/components/DataTable";
import { Dialog } from "@/components/Dialog";
import { FormField, useFormFieldControl } from "@/components/form";
import { ProblemAlert } from "@/components/ProblemAlert";
import { TextLink } from "@/components/TextLink";
import { useToast } from "@/components/Toast";
import { useHeldAccess } from "@/features/access/useHeldAccess";
import { useMe } from "@/features/access/useMe";
import { useFolderList } from "@/features/folders/api";
import { FolderSelect } from "@/features/folders/FolderSelect";
import { cx } from "@/lib/cx";
import { problemOf } from "@/lib/unexpected";
import { useImportTerms } from "./api";
import { glossaryCopy } from "./copy";
import {
  csvTemplate,
  importMediaType,
  jsonTemplate,
  rowNames,
  templateHref,
  type ImportMediaType,
} from "./importTemplates";
import { foldersHolding } from "./TermForm";
import { useScopeLabel } from "./TermOverview";
import styles from "./ImportDialog.module.css";

const copy = glossaryCopy.importTerms;

/** The permission that lets the caller import terms into a folder. */
export const CURATE = "glossary:curate";

/** The folders the caller may import into (glossary:curate there or inherited from above). */
export function useCuratableFolderIds(): ReadonlySet<string> | undefined {
  const held = useHeldAccess();
  const folders = useFolderList();
  if (held.data === undefined || folders.data === undefined) return undefined;
  return new Set(
    foldersHolding(folders.data.folders, held.data, CURATE).map((f) => f.id),
  );
}

/** The file the check read, kept so the import sends exactly the same bytes. */
type Checked = {
  folderId: string;
  bytes: ArrayBuffer;
  mediaType: ImportMediaType;
  result: GlossaryImport;
  /** The term name of each row with a problem or a warning, read from the file. */
  names: ReadonlyMap<number, string>;
};

function namesFor(
  bytes: ArrayBuffer,
  mediaType: ImportMediaType,
  result: GlossaryImport,
): ReadonlyMap<number, string> {
  return result.errors.length + result.warnings.length > 0
    ? rowNames(bytes, mediaType)
    : new Map();
}

const MAX_PROBLEM_CHARS = 2000;

/** The row problems of a 422 import-invalid, read through a strict guard (never raw text). */
export function rowErrorsOf(problem: Problem): GlossaryImportRowError[] | null {
  if (problem.kind !== "problem" || problem.slug !== "import-invalid")
    return null;
  const raw = problem.extensions?.row_errors;
  if (!Array.isArray(raw)) return null;
  const out: GlossaryImportRowError[] = [];
  for (const entry of raw.slice(0, 1000)) {
    if (typeof entry !== "object" || entry === null) continue;
    const { row, field, problem: text } = entry as Record<string, unknown>;
    if (typeof row !== "number" || !Number.isInteger(row) || row < 1) continue;
    if (typeof text !== "string" || text.trim() === "") continue;
    out.push({
      row,
      field: typeof field === "string" ? field.slice(0, 64) : null,
      problem: text.slice(0, MAX_PROBLEM_CHARS),
    });
  }
  return out;
}

function distinctRows(items: readonly { row: number }[]): number {
  return new Set(items.map((item) => item.row)).size;
}

function errorColumns(
  names: ReadonlyMap<number, string>,
): Column<GlossaryImportRowError>[] {
  return [
    {
      id: "row",
      header: copy.row,
      rowHeader: true,
      nowrap: true,
      cell: (item) => item.row,
    },
    {
      id: "name",
      header: copy.termName,
      hideBelow: 768,
      cell: (item) => names.get(item.row) ?? null,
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
      // Below 768px the field leads the problem, so the problem text keeps the width.
      cell: (item) => (
        <div className={styles.problemCell}>
          <span className={styles.phoneField}>
            {item.field ?? copy.wholeRow}
          </span>
          {item.problem}
        </div>
      ),
    },
  ];
}

/** Rows with errors: Row | Term name | Field | Problem. */
function ErrorsTable({
  errors,
  names,
}: Readonly<{
  errors: readonly GlossaryImportRowError[];
  names: ReadonlyMap<number, string>;
}>) {
  const columns = errorColumns(names);
  return (
    <DataTable
      caption={copy.errorsCaption}
      columns={columns}
      rows={[...errors]}
      getRowId={(item) =>
        `${String(item.row)}:${item.field ?? ""}:${item.problem}`
      }
    />
  );
}

/** Rows with warnings: Row | Term name | Similar term | Scope. */
function WarningsTable({
  warnings,
  names,
}: Readonly<{
  warnings: readonly GlossaryImportWarning[];
  names: ReadonlyMap<number, string>;
}>) {
  const scopeOf = useScopeLabel();
  const columns: Column<GlossaryImportWarning>[] = [
    {
      id: "row",
      header: copy.row,
      rowHeader: true,
      nowrap: true,
      cell: (item) => item.row,
    },
    {
      id: "name",
      header: copy.termName,
      hideBelow: 768,
      cell: (item) => names.get(item.row) ?? null,
    },
    {
      id: "similar",
      header: copy.similarTerm,
      cell: (item) => item.similar_name,
    },
    {
      id: "scope",
      header: copy.scope,
      hideBelow: 768,
      cell: (item) => scopeOf(item.folder_id),
    },
  ];
  return (
    <DataTable
      caption={copy.warningsCaption}
      columns={columns}
      rows={[...warnings]}
      getRowId={(item) => `${String(item.row)}:${item.similar_term_id}`}
    />
  );
}

/** The native file input inside the field frame (label, error, aria wiring). */
function FileControl({
  onFile,
}: Readonly<{ onFile: (file: File | null) => void }>) {
  const wiring = useFormFieldControl();
  return (
    <input
      id={wiring.id}
      type="file"
      accept=".csv,.json"
      aria-describedby={wiring["aria-describedby"]}
      aria-invalid={wiring["aria-invalid"]}
      className={cx(styles.file, wiring.invalid && styles.fileInvalid)}
      onChange={(event) => {
        onFile(event.target.files?.[0] ?? null);
      }}
    />
  );
}

/** The CSV and JSON templates, generated in the browser. */
function TemplateLinks({
  owner,
}: Readonly<{ owner: Parameters<typeof csvTemplate>[0] }>) {
  return (
    <ul className={styles.templates} aria-label={copy.templates}>
      <li>
        <TextLink
          href={templateHref(csvTemplate(owner), "text/csv")}
          download="glossary-terms-template.csv"
          className={styles.templateLink}
        >
          <Download size={16} strokeWidth={2} aria-hidden="true" />
          {copy.csvTemplate}
        </TextLink>
      </li>
      <li>
        <TextLink
          href={templateHref(jsonTemplate(owner), "application/json")}
          download="glossary-terms-template.json"
          className={styles.templateLink}
        >
          <Download size={16} strokeWidth={2} aria-hidden="true" />
          {copy.jsonTemplate}
        </TextLink>
      </li>
    </ul>
  );
}

/** The rows with errors and the rows with warnings of a check. */
function CheckTables({
  result,
  names,
}: Readonly<{
  result: Checked["result"];
  names: ReadonlyMap<number, string>;
}>) {
  return (
    <div className={styles.results}>
      {result.errors.length > 0 ? (
        <ErrorsTable errors={result.errors} names={names} />
      ) : null}
      {result.warnings.length > 0 ? (
        <WarningsTable warnings={result.warnings} names={names} />
      ) : null}
    </div>
  );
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

function importFooter({
  formId,
  result,
  errorRows,
  busy,
  onClose,
  onChooseAnother,
  onImport,
}: {
  formId: string;
  result: Checked["result"] | undefined;
  errorRows: number;
  busy: boolean;
  onClose: () => void;
  onChooseAnother: () => void;
  onImport: () => void;
}) {
  if (result === undefined)
    return (
      <>
        <Button variant="ghost" size="small" disabled={busy} onClick={onClose}>
          {copy.close}
        </Button>
        <Button
          type="submit"
          form={formId}
          variant="primary"
          size="small"
          busy={busy}
          busyLabel={copy.checking}
        >
          {copy.check}
        </Button>
      </>
    );
  if (result.errors.length > 0)
    return (
      <>
        <p className={styles.footerNote}>{copy.fixRows(errorRows)}</p>
        <Button variant="ghost" size="small" onClick={onClose}>
          {copy.close}
        </Button>
        <Button variant="secondary" size="small" onClick={onChooseAnother}>
          {copy.chooseAnother}
        </Button>
      </>
    );
  return (
    <>
      <Button variant="ghost" size="small" disabled={busy} onClick={onClose}>
        {copy.close}
      </Button>
      <Button
        variant="primary"
        size="small"
        busy={busy}
        busyLabel={copy.importing}
        onClick={onImport}
      >
        {copy.importAction(result.ready)}
      </Button>
    </>
  );
}

/** The folder when the caller may import into exactly one, else "". */
function onlyFolder(curatable: ReadonlySet<string> | undefined): string {
  const options = curatable === undefined ? [] : [...curatable];
  return options.length === 1 ? (options[0] ?? "") : "";
}

export function ImportDialog({
  open,
  onOpenChange,
  defaultFolder,
}: Readonly<{
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Preselected when the caller may import there (the terms list's Scope filter). */
  defaultFolder?: string;
}>) {
  const id = useId();
  const toast = useToast();
  const navigate = useNavigate();
  const me = useMe();
  const curatable = useCuratableFolderIds();
  const run = useImportTerms();

  const [folderId, setFolderId] = useState("");
  const [file, setFile] = useState<File | null>(null);
  // A new key empties the file input ("Choose another file").
  const [fileKey, setFileKey] = useState(0);
  const [folderError, setFolderError] = useState<string | undefined>();
  const [fileError, setFileError] = useState<string | undefined>();
  const [checked, setChecked] = useState<Checked | null>(null);
  const [unreadable, setUnreadable] = useState<string | null | undefined>();
  const [problem, setProblem] = useState<Problem | null>(null);
  const [reading, setReading] = useState(false);

  // Opening starts fresh, with the folder preselected when there is one obvious choice.
  const [wasOpen, setWasOpen] = useState(open);
  const preselect =
    defaultFolder !== undefined && curatable?.has(defaultFolder)
      ? defaultFolder
      : onlyFolder(curatable);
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
  // The folder list arrives after the dialog opened: take the one obvious choice then.
  if (open && folderId === "" && preselect !== "" && checked === null)
    setFolderId(preselect);

  const busy = run.isPending || reading;
  const owner = me.data?.username ?? me.data?.preferred_username ?? null;

  function showFailure(error: unknown) {
    const found = problemOf(error);
    if (found.kind === "problem" && found.slug === "import-unreadable") {
      setUnreadable(found.detail);
      return;
    }
    setProblem(found);
  }

  async function check() {
    setProblem(null);
    setUnreadable(undefined);
    const missingFolder = folderId === "" ? copy.folderRequired : undefined;
    const missingFile = file === null ? copy.fileRequired : undefined;
    setFolderError(missingFolder);
    setFileError(missingFile);
    if (file === null || folderId === "") return;
    const mediaType = importMediaType(file);
    let bytes: ArrayBuffer;
    setReading(true);
    try {
      bytes = await file.arrayBuffer();
    } catch {
      // The browser could not read the file (moved, or changed since it was chosen).
      setUnreadable(null);
      return;
    } finally {
      setReading(false);
    }
    run.mutate(
      {
        folderId,
        file: new Blob([bytes], { type: mediaType }),
        mediaType,
        dryRun: true,
      },
      {
        onSuccess: (result) => {
          setChecked({
            folderId,
            bytes,
            mediaType,
            result,
            names: namesFor(bytes, mediaType, result),
          });
        },
        onError: showFailure,
      },
    );
  }

  function importAll() {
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
        onSuccess: (result) => {
          toast({ title: copy.imported(result.imported) });
          onOpenChange(false);
          void navigate({ to: "/glossary/proposals" });
        },
        onError: (error) => {
          const found = problemOf(error);
          const rows = rowErrorsOf(found);
          // The file changed meanwhile: the import lists the rows like a check, nothing imported.
          if (rows !== null && rows.length > 0) {
            const again = {
              ...checked.result,
              errors: rows,
              ready: Math.max(checked.result.rows - distinctRows(rows), 0),
            };
            setChecked({
              ...checked,
              result: again,
              names: namesFor(checked.bytes, checked.mediaType, again),
            });
          }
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
  const warningRows = result ? distinctRows(result.warnings) : 0;

  const footer = importFooter({
    formId: `${id}-form`,
    result,
    errorRows,
    busy,
    onClose: () => {
      onOpenChange(false);
    },
    onChooseAnother: chooseAnother,
    onImport: importAll,
  });

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        // A check or an import is running: closing now would hide its result.
        if (!next && busy) return;
        onOpenChange(next);
      }}
      title={copy.title}
      description={result === undefined ? copy.intro : undefined}
      size={896}
      footer={footer}
    >
      {/* Announces the check result when it arrives. */}
      <div aria-live="polite">
        {result ? (
          <p className={styles.summary}>
            {copy.summary(result.ready, errorRows, warningRows)}
          </p>
        ) : null}
      </div>
      {problem ? <ProblemAlert problem={problem} context="action" /> : null}
      {unreadableAlert(unreadable)}
      {result === undefined ? (
        <form
          id={`${id}-form`}
          className={styles.form}
          noValidate
          onSubmit={(event) => {
            event.preventDefault();
            void check();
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
            }}
          />
          <FormField id={`${id}-file`} label={copy.file} error={fileError}>
            <FileControl
              key={fileKey}
              onFile={(next) => {
                setFile(next);
                setUnreadable(undefined);
                setProblem(null);
                if (next !== null) setFileError(undefined);
              }}
            />
          </FormField>
          <TemplateLinks owner={owner} />
        </form>
      ) : (
        <CheckTables result={result} names={checked?.names ?? new Map()} />
      )}
    </Dialog>
  );
}
