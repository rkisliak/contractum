// The draft editor (D-UI-09-10..16, D-UI-10-04..07): Monaco over the stored bytes, Save with
// If-Match (a 412 or a precondition 409 opens the conflict dialog: the server copy and my edits
// side by side, then reload the server copy or keep my edits), Validate (findings at their JSON
// pointers, greyed when the buffer moved on), Discard,
// and Publish with the gate result: blocking findings, warnings, the semver refusal callouts.
// The editor fills the window while it is the last element (a large fixed height once findings
// show below it), and "Expand editor" opens the same buffer full screen with the editing actions.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useBlocker, useNavigate } from "@tanstack/react-router";
import {
  BookOpenText,
  CheckCheck,
  Download,
  GitCompare,
  Rocket,
  Save,
  Trash2,
} from "lucide-react";
import {
  useCallback,
  useId,
  useMemo,
  useRef,
  useState,
  type ComponentProps,
  type ReactNode,
  type Ref,
  type RefObject,
} from "react";
import { isApiError, type Problem } from "@/api/problem";
import type { ContractDraft, Folder } from "@/api/types";
import { Alert } from "@/components/Alert";
import { Badge } from "@/components/Badge";
import { Button, ButtonLink, IconButton } from "@/components/Button";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { CopyButton } from "@/components/CopyButton";
import { Dialog } from "@/components/Dialog";
import { NotFound } from "@/components/NotFound";
import { ProblemAlert } from "@/components/ProblemAlert";
import { Skeleton } from "@/components/states";
import { Tooltip } from "@/components/Tooltip";
import {
  CodeEditor,
  DiffView,
  type CodeEditorHandle,
} from "@/features/editor/CodeEditor";
import {
  EditorDialog,
  ExpandEditorButton,
} from "@/features/editor/EditorDialog";
import { locatePointer, type TextRange } from "@/features/editor/pointerMap";
import { useCapabilities } from "@/features/access/useCapabilities";
import { useFolderList } from "@/features/folders/api";
import { glossaryCopy } from "@/features/glossary/copy";
import { useTermSuggestionFetcher } from "@/features/glossary/api";
import { parseDocumentModel } from "@/features/glossary/picker/documentModel";
import { createGlossaryAssist } from "@/features/glossary/picker/glossaryAssist";
import { useOptOutAction } from "@/features/glossary/picker/OptOutAction";
import { withoutDuplicateHints } from "@/features/glossary/picker/optOut";
import { GlossaryWorkspace } from "@/features/glossary/picker/GlossaryPanel";
import { useGlossaryHints } from "@/features/glossary/picker/useGlossaryHints";
import { isNotFound, problemOf } from "@/lib/unexpected";
import { firstSemver } from "@/lib/text";
import { contractName } from "./ContractLayout";
import { publishedDocumentStatus } from "./ContractVersions";
import { publishStatusCopy } from "./copy";
import {
  contractKeys,
  fetchDraftDocument,
  fileNameFor,
  formatOf,
  saveText,
  useApi,
  useContract,
} from "./api";
import { FindingsPanel, markersFor } from "./FindingsPanel";
import { replaceTopLevelId, replaceTopLevelStatus } from "./idEdit";
import { documentStatus, PublishDialog } from "./PublishDialog";
import {
  flattenReport,
  hasFinding,
  summaryOf,
  type UnifiedFinding,
} from "./report";
import styles from "./Contracts.module.css";
import { PrincipalName, usePrincipalLabel } from "@/components/PrincipalName";

type ReportState = {
  kind: "save" | "validate" | "gate";
  report: unknown;
  /** The buffer the report was computed for. */
  text: string;
  revision: number;
  runId?: string | null;
};

export function semverConflictCopy(
  problem: Problem,
  declared: string | null,
): string {
  const ext = problem.kind === "problem" ? (problem.extensions ?? {}) : {};
  const highest =
    typeof ext.highest_semver === "string" ? ext.highest_semver : null;
  return `Version ${declared ?? "this version"} already exists or is below the highest${
    highest ? ` (${highest})` : ""
  }. Choose a higher version.`;
}

export function breakingCopy(message: string, declared: string | null): string {
  const required = firstSemver(message);
  return `Breaking changes need a new major version. Declared ${declared ?? "this version"}${
    required ? `; required at least ${required}` : ""
  }.`;
}

/** The two ids of a 422 odcs-id-mismatch, or null for any other problem. */
export function idMismatchOf(
  problem: Problem | null,
): { expected: string; found: string | null } | null {
  if (problem?.kind !== "problem" || problem.slug !== "odcs-id-mismatch") {
    return null;
  }
  const ext = problem.extensions ?? {};
  if (typeof ext.expected_odcs_id !== "string" || ext.expected_odcs_id === "") {
    return null;
  }
  return {
    expected: ext.expected_odcs_id,
    found: typeof ext.found_odcs_id === "string" ? ext.found_odcs_id : null,
  };
}

function isConflict(error: unknown): boolean {
  return (
    isApiError(error) &&
    error.problem.kind === "problem" &&
    (error.problem.status === 412 ||
      (error.problem.status === 409 &&
        error.problem.slug === "precondition-failed"))
  );
}

/** The draft's metadata and its stored document. */
function useDraftQueries(contractId: string, draftId: string) {
  const api = useApi();
  const meta = useQuery({
    queryKey: contractKeys.draft(contractId, draftId),
    queryFn: async (): Promise<ContractDraft> => {
      const { data } = await api.GET(
        "/api/v1/contracts/contracts/{contract_id}/drafts/{draft_id}",
        {
          params: { path: { contract_id: contractId, draft_id: draftId } },
        },
      );
      if (!data) throw new Error("GET draft had no body");
      return data;
    },
    retry: false,
  });
  const doc = useQuery({
    queryKey: [...contractKeys.draft(contractId, draftId), "document"],
    queryFn: () => fetchDraftDocument(api, contractId, draftId),
    retry: false,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  });
  return { meta, doc };
}

/** What the editor shows about the buffer: findings, glossary hints, markers and assistance. */
function useDraftDiagnostics({
  text,
  language,
  report,
  glossaryFolderId,
  readOnly,
  editorRef,
  onPickTerm,
}: Readonly<{
  text: string;
  language: ReturnType<typeof formatOf>;
  report: ReportState | null;
  glossaryFolderId: string | null;
  readOnly: boolean;
  editorRef: RefObject<CodeEditorHandle | null>;
  onPickTerm: (termId: string) => void;
}>) {
  const findings = useMemo(
    () => (report ? flattenReport(report.report) : []),
    [report],
  );
  const stale = report !== null && report.text !== text;
  const locate = (pointer: string) =>
    locatePointer(report?.text ?? text, pointer, language);
  // Glossary hints (PICK-03..05, PICK-07): warnings computed in the browser for the current text.
  // They show as markers and findings rows only; Save, Validate and Publish never read them.
  const hints = useGlossaryHints(text, language, glossaryFolderId);
  const hintModel = hints.model;
  const locateHint = useMemo(
    () =>
      hintModel
        ? (pointer: string) => locatePointer(hintModel.text, pointer, language)
        : undefined,
    [hintModel, language],
  );
  // A server finding that asks for a binding replaces the local look-alike hint on that column.
  const liveHints = useMemo(
    () =>
      report && !stale
        ? withoutDuplicateHints(hints.findings, findings)
        : hints.findings,
    [report, stale, hints.findings, findings],
  );
  // "Mark intentionally not bound" on a binding finding of the current text (MAND-04).
  const optOut = useOptOutAction({
    text,
    language,
    enabled: !readOnly && report !== null && !stale,
    applyEdit: (edit) => {
      editorRef.current?.applyEdit(edit);
    },
  });
  const markers = useMemo(
    () => [
      ...(report && !stale
        ? markersFor(findings, (pointer) =>
            locatePointer(report.text, pointer, language),
          )
        : []),
      ...(locateHint ? markersFor(liveHints, locateHint) : []),
    ],
    [findings, report, stale, language, liveHints, locateHint],
  );
  // The editor's completion and hover read the last hints: the providers are registered again
  // only when the hints change (after a pause in typing), never on every render.
  const fetchTerms = useTermSuggestionFetcher();
  const hintMatches = hints.matches;
  const assist = useMemo(
    () =>
      readOnly
        ? undefined
        : createGlossaryAssist({
            getModel: (value) =>
              hintModel?.text === value
                ? hintModel
                : parseDocumentModel(value, language),
            getMatches: () => hintMatches,
            fetchTerms,
            onPick: onPickTerm,
          }),
    [readOnly, language, fetchTerms, hintModel, hintMatches, onPickTerm],
  );
  return {
    findings,
    stale,
    locate,
    hints,
    locateHint,
    liveHints,
    optOut,
    markers,
    assist,
  };
}

type PublishRefusal =
  | { kind: "gate"; report: unknown; runId: string | null }
  | { kind: "semver"; problem: Problem }
  | { kind: "conflict" };

/** The refusals of a publish that the editor explains itself; null for any other failure. */
function publishRefusal(error: unknown): PublishRefusal | null {
  if (!isApiError(error) || error.problem.kind !== "problem") return null;
  const { problem } = error;
  if (problem.slug === "contract-validation-failed") {
    const ext = problem.extensions ?? {};
    return {
      kind: "gate",
      report: ext.report,
      runId: typeof ext.run_id === "string" ? ext.run_id : null,
    };
  }
  if (problem.slug === "semver-conflict") return { kind: "semver", problem };
  return isConflict(error) ? { kind: "conflict" } : null;
}

function expandedTitle(
  contract: Parameters<typeof contractName>[0] | undefined,
  declared: string | null,
): string {
  const name = contract ? contractName(contract) : "Contract";
  const version = declared ? ` ${declared}` : "";
  return `${name} · Draft${version}`;
}

function DraftLoadError({
  contractId,
  error,
  onRetry,
}: Readonly<{
  contractId: string;
  error: unknown;
  onRetry: () => void;
}>) {
  if (isNotFound(error))
    return (
      <NotFound
        nested
        back={{ label: "drafts", to: `/contracts/${contractId}/drafts` }}
      />
    );
  return <ProblemAlert problem={problemOf(error)} onRetry={onRetry} />;
}

/** A refused save: the id mismatch with its fix (when one is offered), or the problem. */
function SaveAlerts({
  idMismatch,
  problem,
  fixed,
  text,
  readOnly,
  onFix,
}: Readonly<{
  idMismatch: ReturnType<typeof idMismatchOf>;
  problem: Problem | null;
  /** The buffer with the contract's id put back, or null when it cannot be rewritten. */
  fixed: string | null;
  text: string;
  readOnly: boolean;
  onFix: (fixed: string) => void;
}>) {
  if (!idMismatch)
    return problem ? <ProblemAlert problem={problem} context="action" /> : null;
  return (
    <Alert
      intent="danger"
      title="Draft not saved: the document id does not match this contract"
      action={
        !readOnly && fixed !== null && fixed !== text ? (
          <Button
            variant="secondary"
            size="small"
            onClick={() => {
              onFix(fixed);
            }}
          >
            Put the contract&apos;s id back
          </Button>
        ) : undefined
      }
    >
      <p>
        This contract&apos;s id is{" "}
        <span className={styles.ident}>{idMismatch.expected}</span>.
        {idMismatch.found !== null ? (
          <>
            {" "}
            The document says{" "}
            <span className={styles.ident}>{idMismatch.found}</span>.
          </>
        ) : null}
      </p>
    </Alert>
  );
}

/** Publish, disabled with a reason while the buffer has unsaved changes. */
function PublishControl({
  dirty,
  onPublish,
}: Readonly<{ dirty: boolean; onPublish: () => void }>) {
  if (dirty)
    return (
      <Tooltip content="Save first">
        <span>
          <Button variant="outline-brand" size="small" icon={Rocket} disabled>
            Publish
          </Button>
        </span>
      </Tooltip>
    );
  return (
    <Button
      variant="outline-brand"
      size="small"
      icon={Rocket}
      onClick={onPublish}
    >
      Publish
    </Button>
  );
}

/** Why the last publish was refused: the version conflict and the gate's blocking findings. */
function PublishRefusals({
  contractId,
  draftId,
  declared,
  report,
  semverProblem,
}: Readonly<{
  contractId: string;
  draftId: string;
  declared: string | null;
  report: ReportState | null;
  semverProblem: Problem | null;
}>) {
  return (
    <>
      {semverProblem ? (
        <Alert intent="danger" title="Publish refused: version conflict">
          {semverConflictCopy(semverProblem, declared)}
        </Alert>
      ) : null}
      {report?.kind === "gate" ? (
        <GateRefusal
          contractId={contractId}
          draftId={draftId}
          declared={declared}
          gate={report}
        />
      ) : null}
    </>
  );
}

function GateRefusal({
  contractId,
  draftId,
  declared,
  gate,
}: Readonly<{
  contractId: string;
  draftId: string;
  declared: string | null;
  gate: ReportState;
}>) {
  const { blockingCount } = summaryOf(gate.report);
  const breaking = hasFinding(gate.report, "semver-breaking-change");
  const plural = blockingCount === 1 ? "" : "s";
  return (
    <>
      <Alert
        intent="danger"
        title={`Publish blocked: ${String(blockingCount)} blocking finding${plural}`}
        action={
          gate.runId ? (
            <CopyButton
              value={gate.runId}
              label="Copy run ID"
              copiedLabel="Run ID copied"
            />
          ) : undefined
        }
      >
        <p>
          Nothing was published. Fix the blocking findings below, save, and
          publish again.
        </p>
        {gate.runId ? (
          <p>
            Run <span className={styles.ident}>{gate.runId}</span>
          </p>
        ) : null}
      </Alert>
      {breaking ? (
        <Alert
          intent="warning"
          title="Breaking changes need a new major version"
        >
          <p>{breakingCopy(breaking.message, declared)}</p>
          <Link
            to="/contracts/$contractId/diff"
            params={{ contractId }}
            search={{ from: "latest", to: draftId }}
            className={styles.rowLink}
          >
            View breaking changes
          </Link>
        </Alert>
      ) : null}
    </>
  );
}

/** The findings below the editor: the last report, else the glossary hints when there are any. */
function DraftFindings({
  report,
  findings,
  stale,
  locate,
  hintFindings,
  liveHints,
  locateHint,
  revalidateLabel,
  busy,
  onRevalidate,
  rowAction,
  editorRef,
}: Readonly<{
  report: ReportState | null;
  findings: UnifiedFinding[];
  stale: boolean;
  locate: (pointer: string) => TextRange | null;
  hintFindings: UnifiedFinding[];
  liveHints: UnifiedFinding[];
  locateHint: ((pointer: string) => TextRange | null) | undefined;
  revalidateLabel: string;
  busy: boolean;
  onRevalidate: () => void;
  rowAction: ComponentProps<typeof FindingsPanel>["rowAction"];
  editorRef: RefObject<CodeEditorHandle | null>;
}>) {
  const reveal = (range: TextRange) => {
    editorRef.current?.revealLine(range.line, range.column);
  };
  if (report)
    return (
      <FindingsPanel
        heading={
          report.kind === "gate" ? "Publish gate result" : "Validation findings"
        }
        findings={findings}
        locate={stale ? undefined : locate}
        onReveal={reveal}
        stale={
          stale
            ? {
                revision: report.revision,
                onRevalidate,
                revalidateLabel,
                busy,
              }
            : undefined
        }
        live={liveHints}
        liveLocate={locateHint}
        rowAction={rowAction}
      />
    );
  if (hintFindings.length === 0) return null;
  return (
    <FindingsPanel
      heading={glossaryCopy.picker.hints.heading}
      findings={[]}
      live={hintFindings}
      liveLocate={locateHint}
      onReveal={reveal}
    />
  );
}

/** A save refused because the server copy moved on: both texts, then reload or keep mine. */
function ConflictDialog({
  conflict,
  serverText,
  text,
  language,
  keeping,
  onClose,
  onReload,
  onKeep,
}: Readonly<{
  conflict: ContractDraft | null;
  serverText: string | null;
  text: string;
  language: ReturnType<typeof formatOf>;
  keeping: boolean;
  onClose: () => void;
  onReload: () => void;
  onKeep: () => void;
}>) {
  const conflictBy = usePrincipalLabel(conflict?.updated_by);
  return (
    <Dialog
      open={conflict !== null}
      size={1280}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
      title="This draft changed on the server"
      description={
        conflict
          ? `Someone saved revision ${String(conflict.revision)} (by ${conflictBy}) after you opened it. Your edits are not saved yet.`
          : undefined
      }
      footer={
        <>
          <Button variant="secondary" size="small" onClick={onReload}>
            Reload latest
          </Button>
          <Button
            variant="primary"
            size="small"
            busy={keeping}
            busyLabel="Saving…"
            onClick={onKeep}
          >
            Keep my edits
          </Button>
        </>
      }
    >
      <div className={styles.stack}>
        <p className={styles.muted}>
          &quot;Reload latest&quot; discards your edits and loads the server
          copy. &quot;Keep my edits&quot; saves your buffer over it.
        </p>
        {conflict ? (
          <ConflictComparison
            revision={conflict.revision}
            serverText={serverText}
            text={text}
            language={language}
          />
        ) : null}
      </div>
    </Dialog>
  );
}

function ConflictComparison({
  revision,
  serverText,
  text,
  language,
}: Readonly<{
  revision: number;
  serverText: string | null;
  text: string;
  language: ReturnType<typeof formatOf>;
}>) {
  if (serverText === null)
    return (
      <Alert intent="warning">
        The server copy could not be loaded for comparison. Open the draft in
        another tab to see it before you choose.
      </Alert>
    );
  return (
    <>
      <div className={styles.diffCaptions} aria-hidden="true">
        <span>Server copy (revision {String(revision)})</span>
        <span>Your unsaved edits</span>
      </div>
      <DiffView
        original={serverText}
        modified={text}
        language={language}
        height="24rem"
        originalLabel={`Server copy, revision ${String(revision)}`}
        modifiedLabel="Your unsaved edits"
      />
    </>
  );
}

/** Asks before a navigation that would drop unsaved changes. */
function LeaveDialog({
  blocker,
}: Readonly<{
  blocker: {
    status: "blocked" | "idle";
    reset?: () => void;
    proceed?: () => void;
  };
}>) {
  return (
    <Dialog
      open={blocker.status === "blocked"}
      onOpenChange={(open) => {
        if (!open) blocker.reset?.();
      }}
      title="Leave without saving?"
      description="Your unsaved changes to this draft will be lost."
      footer={
        <>
          <Button
            variant="secondary"
            size="small"
            onClick={() => blocker.reset?.()}
          >
            Keep editing
          </Button>
          <Button
            variant="danger"
            size="small"
            onClick={() => blocker.proceed?.()}
          >
            Leave without saving
          </Button>
        </>
      }
    />
  );
}

/**
 * The editor's copy of the draft: seeded once from the first load (and again after an explicit
 * reload clears `saved`).
 */
function useDraftBuffer(
  doc: { text: string } | undefined,
  meta: ContractDraft | undefined,
) {
  const [buffer, setBuffer] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const [etag, setEtag] = useState<string | null>(null);
  const [revision, setRevision] = useState<number | null>(null);
  const [declared, setDeclared] = useState<string | null>(null);
  if (doc && meta && saved === null) {
    setSaved(doc.text);
    setBuffer(doc.text);
    setEtag(meta.etag);
    setRevision(meta.revision);
    setDeclared(meta.declared_version);
  }
  return {
    buffer,
    setBuffer,
    saved,
    setSaved,
    etag,
    setEtag,
    revision,
    setRevision,
    declared,
    setDeclared,
  };
}

/** "Change status to active" in the publish dialog: only an existing status value is rewritten. */
function activatedText(
  saved: string | null,
  status: ReturnType<typeof documentStatus>,
  language: ReturnType<typeof formatOf>,
): string | null {
  if (saved === null || status === undefined || status === "active")
    return null;
  return replaceTopLevelStatus(saved, language, "active");
}

function SaveButton({
  hidden,
  busy,
  dirty,
  onSave,
}: Readonly<{
  hidden: boolean;
  busy: boolean;
  dirty: boolean;
  onSave: () => void;
}>) {
  if (hidden) return null;
  return (
    <Button
      variant="primary"
      size="small"
      icon={Save}
      busy={busy}
      busyLabel="Saving…"
      disabled={!dirty}
      onClick={onSave}
    >
      Save draft
    </Button>
  );
}

function GlossaryToggle({
  ref,
  hidden,
  open,
  panelId,
  onToggle,
}: Readonly<{
  ref: Ref<HTMLButtonElement>;
  hidden: boolean;
  open: boolean;
  panelId: string;
  onToggle: () => void;
}>) {
  if (hidden) return null;
  return (
    <Button
      ref={ref}
      variant={open ? "primary" : "secondary"}
      size="small"
      icon={BookOpenText}
      aria-expanded={open}
      aria-controls={open ? panelId : undefined}
      onClick={onToggle}
    >
      {glossaryCopy.picker.toggle}
    </Button>
  );
}

function ReadOnlyNotice({
  readOnly,
  archived,
}: Readonly<{ readOnly: boolean; archived: boolean }>) {
  if (!readOnly) return null;
  return (
    <Alert intent="info">
      {archived
        ? "Archived folder: read-only."
        : "You can view this draft but not edit it."}
    </Alert>
  );
}

function isArchived(folders: Folder[], folderId: string | undefined): boolean {
  return folders.find((folder) => folder.id === folderId)?.archived ?? false;
}

function draftAccess(
  caps: ReturnType<typeof useCapabilities>,
  archived: boolean,
) {
  return {
    readOnly: !caps.isPending && (!caps.can("contract:update") || archived),
    canPublish: caps.can("contract:publish") && !archived,
  };
}

/** The draft toolbar: the editing actions, then download and "Expand editor". */
function DraftActions({
  contractId,
  draftId,
  latest,
  readOnly,
  canPublish,
  dirty,
  saveButton,
  validateButton,
  glossaryButton,
  downloadButton,
  onPublish,
  onDiscard,
  onExpand,
}: Readonly<{
  contractId: string;
  draftId: string;
  latest: string | null;
  readOnly: boolean;
  canPublish: boolean;
  dirty: boolean;
  saveButton: ReactNode;
  validateButton: ReactNode;
  glossaryButton: ReactNode;
  downloadButton: ReactNode;
  onPublish: () => void;
  onDiscard: () => void;
  onExpand: () => void;
}>) {
  return (
    <div
      className={styles.editorToolbar}
      role="toolbar"
      aria-label="Draft actions"
    >
      {saveButton}
      {validateButton}
      {canPublish ? (
        <PublishControl dirty={dirty} onPublish={onPublish} />
      ) : null}
      {latest ? (
        <ButtonLink
          variant="ghost"
          size="small"
          icon={GitCompare}
          to="/contracts/$contractId/diff"
          params={{ contractId }}
          search={{ from: "latest", to: draftId }}
        >
          Compare with Latest
        </ButtonLink>
      ) : null}
      {glossaryButton}
      {!readOnly ? (
        <Button variant="ghost" size="small" icon={Trash2} onClick={onDiscard}>
          Discard draft
        </Button>
      ) : null}
      <span className={styles.spacer} />
      {downloadButton}
      <ExpandEditorButton onClick={onExpand} />
    </div>
  );
}

export function DraftEditor({
  contractId,
  draftId,
}: Readonly<{
  contractId: string;
  draftId: string;
}>) {
  const api = useApi();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const contract = useContract(contractId);
  const caps = useCapabilities(contract.data?.folder_id ?? null);
  const folders = useFolderList(true).data?.folders ?? [];
  const archived = isArchived(folders, contract.data?.folder_id);
  const editorRef = useRef<CodeEditorHandle | null>(null);
  const leaving = useRef(false);

  const { meta, doc } = useDraftQueries(contractId, draftId);

  const {
    buffer,
    setBuffer,
    saved,
    setSaved,
    etag,
    setEtag,
    revision,
    setRevision,
    declared,
    setDeclared,
  } = useDraftBuffer(doc.data, meta.data);
  const [report, setReport] = useState<ReportState | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  // "Change status to active" was used: an info Alert under the toolbar asks for review and a save.
  const [statusChanged, setStatusChanged] = useState(false);
  const [busy, setBusy] = useState<
    "save" | "validate" | "publish" | "keep" | null
  >(null);
  const [conflict, setConflict] = useState<ContractDraft | null>(null);
  // The server's current document for the conflict comparison (null: it could not be loaded).
  const [conflictText, setConflictText] = useState<string | null>(null);
  const [publishOpen, setPublishOpen] = useState(false);
  const [publishProblem, setPublishProblem] = useState<Problem | null>(null);
  const [semverProblem, setSemverProblem] = useState<Problem | null>(null);
  const [discardOpen, setDiscardOpen] = useState(false);
  // The full-screen editor; the page editor is unmounted while it is open.
  const [expanded, setExpanded] = useState(false);
  // The Glossary panel beside the editor (Phase 21 field picker), on the page and full screen.
  const [glossaryOpen, setGlossaryOpen] = useState(false);
  // The term the panel shows after a column-name suggestion was accepted (null: the panel's list).
  const [pickedTerm, setPickedTerm] = useState<string | null>(null);
  const glossaryId = useId();
  const pageGlossaryButton = useRef<HTMLButtonElement | null>(null);
  const dialogGlossaryButton = useRef<HTMLButtonElement | null>(null);

  const text = buffer ?? "";
  const dirty = saved !== null && buffer !== saved;
  // Publish is disabled while dirty, so the saved bytes are exactly what publish sends.
  const savedStatus = useMemo(() => documentStatus(saved), [saved]);
  const language = formatOf(meta.data?.media_type);
  // "Change status to active" in the publish dialog: only an existing status value is rewritten.
  const statusFixed = useMemo(
    () => activatedText(saved, savedStatus, language),
    [saved, savedStatus, language],
  );
  const { readOnly, canPublish } = draftAccess(caps, archived);

  const blocker = useBlocker({
    shouldBlockFn: () => dirty && !leaving.current,
    enableBeforeUnload: () => dirty,
    withResolver: true,
  });

  const pickTerm = useCallback(
    (termId: string) => {
      setPickedTerm(termId);
      setGlossaryOpen(true);
    },
    [setPickedTerm, setGlossaryOpen],
  );
  const {
    findings,
    stale,
    locate,
    hints,
    locateHint,
    liveHints,
    optOut,
    markers,
    assist,
  } = useDraftDiagnostics({
    text,
    language,
    report,
    glossaryFolderId: caps.can("glossary:read-approved")
      ? (contract.data?.folder_id ?? null)
      : null,
    readOnly,
    editorRef,
    onPickTerm: pickTerm,
  });
  // A refused save whose document id is not the contract's: name both ids and offer the fix.
  const idMismatch = idMismatchOf(problem);
  const idFixed = idMismatch
    ? replaceTopLevelId(text, language, idMismatch.expected)
    : null;

  async function put(body: string, ifMatch: string) {
    const { data } = await api.PUT(
      "/api/v1/contracts/contracts/{contract_id}/drafts/{draft_id}",
      {
        params: {
          path: { contract_id: contractId, draft_id: draftId },
          header: { "If-Match": ifMatch },
        },
        body,
        bodySerializer: (value: string) => value,
        headers: {
          "Content-Type": meta.data?.media_type ?? "application/yaml",
        },
      },
    );
    if (!data) throw new Error("PUT draft had no body");
    setSaved(body);
    setEtag(data.draft.etag);
    setRevision(data.draft.revision);
    setDeclared(data.draft.declared_version);
    const validation = data.validation as { status?: string };
    setReport({
      kind: "save",
      report:
        validation.status === "completed"
          ? data.validation
          : { structural: data.structural_validation },
      text: body,
      revision: data.draft.revision,
    });
    queryClient.setQueryData(
      contractKeys.draft(contractId, draftId),
      data.draft,
    );
    void queryClient.invalidateQueries({
      queryKey: contractKeys.drafts(contractId),
    });
    void queryClient.invalidateQueries({
      queryKey: contractKeys.detail(contractId),
    });
    return data;
  }

  async function openConflict() {
    const [{ data }, server] = await Promise.all([
      api.GET("/api/v1/contracts/contracts/{contract_id}/drafts/{draft_id}", {
        params: { path: { contract_id: contractId, draft_id: draftId } },
      }),
      // Same notation as the buffer, so the comparison shows real changes only.
      fetchDraftDocument(api, contractId, draftId, language).then(
        (result) => result.text,
        () => null,
      ),
    ]);
    setConflictText(server);
    // Dialogs never nest: a save refused from the full-screen editor closes it first.
    setExpanded(false);
    setConflict(data ?? null);
  }

  async function save(): Promise<boolean> {
    if (etag === null || buffer === null) return false;
    setBusy("save");
    setProblem(null);
    setNotice(null);
    try {
      await put(buffer, etag);
      setStatusChanged(false);
      setNotice("Draft saved.");
      return true;
    } catch (error) {
      if (isConflict(error)) await openConflict();
      else setProblem(problemOf(error));
      return false;
    } finally {
      setBusy(null);
    }
  }

  async function validate() {
    if (dirty && !(await save())) return;
    setBusy("validate");
    setProblem(null);
    try {
      const { data } = await api.POST(
        "/api/v1/contracts/contracts/{contract_id}/drafts/{draft_id}/validate",
        { params: { path: { contract_id: contractId, draft_id: draftId } } },
      );
      if (data)
        setReport({
          kind: "validate",
          report: data.report,
          text: buffer ?? "",
          revision: revision ?? 0,
        });
    } catch (error) {
      setProblem(problemOf(error));
    } finally {
      setBusy(null);
    }
  }

  async function reloadLatest() {
    setConflict(null);
    setReport(null);
    setStatusChanged(false);
    // Re-seed only once the newer server copy is in the cache: clearing first would re-seed
    // from the still-cached old document (and its old ETag) on the next render.
    await queryClient.invalidateQueries({
      queryKey: contractKeys.draft(contractId, draftId),
    });
    setSaved(null);
    setBuffer(null);
  }

  async function keepMine() {
    if (!conflict || buffer === null) return;
    setBusy("keep");
    try {
      await put(buffer, conflict.etag);
      setStatusChanged(false);
      setConflict(null);
      setNotice("Draft saved over the newer server copy.");
    } catch (error) {
      setConflict(null);
      setProblem(problemOf(error));
    } finally {
      setBusy(null);
    }
  }

  async function publish() {
    if (etag === null) return;
    setBusy("publish");
    setPublishProblem(null);
    setSemverProblem(null);
    try {
      const { data } = await api.POST(
        "/api/v1/contracts/contracts/{contract_id}/drafts/{draft_id}/publish",
        {
          params: {
            path: { contract_id: contractId, draft_id: draftId },
            header: { "If-Match": etag },
          },
        },
      );
      setPublishOpen(false);
      // Publishing consumes the draft: leave the editor first, then drop the draft's queries so
      // nothing refetches it (a 404), and refresh the rest of the contract.
      leaving.current = true;
      if (data)
        await navigate({
          to: "/contracts/$contractId/versions",
          params: { contractId },
          search: {
            published: data.semver,
            status: data.status,
            ...publishedDocumentStatus(savedStatus),
          },
        });
      queryClient.removeQueries({
        queryKey: contractKeys.draft(contractId, draftId),
      });
      await queryClient.invalidateQueries({
        queryKey: contractKeys.all(contractId),
      });
      await queryClient.invalidateQueries({ queryKey: contractKeys.lists });
    } catch (error) {
      await showPublishFailure(error);
    } finally {
      setBusy(null);
    }
  }

  async function showPublishFailure(error: unknown) {
    const refusal = publishRefusal(error);
    if (refusal === null) {
      setPublishProblem(problemOf(error));
      return;
    }
    setPublishOpen(false);
    if (refusal.kind === "gate")
      setReport({
        kind: "gate",
        report: refusal.report,
        text: buffer ?? "",
        revision: revision ?? 0,
        runId: refusal.runId,
      });
    else if (refusal.kind === "semver") setSemverProblem(refusal.problem);
    else await openConflict();
  }

  if (meta.isError || doc.isError)
    return (
      <DraftLoadError
        contractId={contractId}
        error={meta.error ?? doc.error}
        onRetry={() => void meta.refetch()}
      />
    );
  if (!meta.data || buffer === null) return <Skeleton label="draft" rows={8} />;

  const latest = contract.data?.latest_version?.semver ?? null;
  const validateLabel =
    dirty && !readOnly ? "Save and validate" : "Validate draft";

  // The editing controls, shared by the page toolbar and the full-screen editor so both render
  // the same handlers, busy states and labels.
  const stateBadge = dirty ? (
    <Badge intent="warning">Unsaved changes</Badge>
  ) : (
    <Badge intent="success">Saved</Badge>
  );
  const saveButton = (
    <SaveButton
      hidden={readOnly}
      busy={busy === "save"}
      dirty={dirty}
      onSave={() => void save()}
    />
  );
  const validateButton = (
    <Button
      variant="secondary"
      size="small"
      icon={CheckCheck}
      busy={busy === "validate"}
      busyLabel="Validating…"
      onClick={() => void validate()}
    >
      {validateLabel}
    </Button>
  );
  // An icon button beside "Expand editor": as a labelled button the toolbar no longer fits one
  // row next to the Glossary toggle.
  const downloadButton = (
    <Tooltip content="Download buffer" side="bottom" align="end">
      <IconButton
        icon={Download}
        size={36}
        variant="secondary"
        aria-label="Download buffer"
        onClick={() => {
          saveText(
            text,
            fileNameFor(
              contract.data?.odcs_id ?? "contract",
              `draft-${declared ?? "unversioned"}`,
              language,
            ),
            meta.data.media_type,
          );
        }}
      />
    </Tooltip>
  );
  const statusLine = <output className={styles.status}>{notice}</output>;
  // Shown under the save action until the change is saved (or undone: nothing left to save).
  const statusChangedAlert =
    statusChanged && dirty ? (
      <Alert intent="info">{publishStatusCopy.changed}</Alert>
    ) : null;
  // A refused save: the id mismatch with its fix, or the problem.
  const saveAlerts = (
    <SaveAlerts
      idMismatch={idMismatch}
      problem={problem}
      fixed={idFixed}
      text={text}
      readOnly={readOnly}
      onFix={(fixed) => {
        setBuffer(fixed);
        setProblem(null);
        setNotice(null);
      }}
    />
  );
  const glossaryToggle = {
    hidden: readOnly,
    open: glossaryOpen,
    panelId: glossaryId,
    onToggle: () => {
      setGlossaryOpen((open) => !open);
    },
  };
  // The editor and the panel: the panel reads the cursor and hands back one edit, which the
  // editor applies as one undo step. The logic lives in features/glossary/picker.
  const withGlossary = (editor: ReactNode, fill = false) => (
    <GlossaryWorkspace
      open={glossaryOpen && !readOnly}
      id={glossaryId}
      fill={fill}
      editor={editor}
      text={text}
      language={language}
      folderId={contract.data?.folder_id ?? null}
      selectedTermId={pickedTerm}
      onSelectedTermChange={setPickedTerm}
      cursorOffset={() => editorRef.current?.cursorOffset() ?? null}
      onEdit={(edit) => {
        editorRef.current?.applyEdit(edit);
      }}
      onClose={() => {
        setGlossaryOpen(false);
        (expanded ? dialogGlossaryButton : pageGlossaryButton).current?.focus();
      }}
    />
  );
  const editorProps = {
    value: text,
    onChange: setBuffer,
    language,
    readOnly,
    markers,
    assist,
    label: `Draft ${declared ?? ""} document`,
    onSave: () => {
      if (!readOnly && dirty) void save();
    },
  };

  return (
    <section className={styles.stack} aria-label="Draft editor">
      <div className={styles.toolbar}>
        <span className={styles.badges}>
          <Badge intent="neutral">Draft {declared ?? ""}</Badge>
          <Badge intent="neutral">
            Revision {revision ?? meta.data.revision}
          </Badge>
          {stateBadge}
        </span>
        <span className={styles.muted}>
          Last saved by <PrincipalName id={meta.data.updated_by} />
        </span>
      </div>
      <ReadOnlyNotice readOnly={readOnly} archived={archived} />
      <DraftActions
        contractId={contractId}
        draftId={draftId}
        latest={latest}
        readOnly={readOnly}
        canPublish={canPublish}
        dirty={dirty}
        saveButton={saveButton}
        validateButton={validateButton}
        glossaryButton={
          <GlossaryToggle ref={pageGlossaryButton} {...glossaryToggle} />
        }
        downloadButton={downloadButton}
        onPublish={() => {
          setPublishProblem(null);
          setPublishOpen(true);
        }}
        onDiscard={() => {
          setDiscardOpen(true);
        }}
        onExpand={() => {
          setExpanded(true);
        }}
      />
      {statusChangedAlert}
      {statusLine}
      {saveAlerts}
      <PublishRefusals
        contractId={contractId}
        draftId={draftId}
        declared={declared}
        report={report}
        semverProblem={semverProblem}
      />
      {expanded
        ? null
        : // Fills the window while it is the last element; with findings below, a large fixed
          // height keeps them reachable.
          withGlossary(
            <CodeEditor
              ref={editorRef}
              {...editorProps}
              fit={report || hints.findings.length > 0 ? "tall" : "fill"}
            />,
          )}
      <DraftFindings
        report={report}
        findings={findings}
        stale={stale}
        locate={locate}
        hintFindings={hints.findings}
        liveHints={liveHints}
        locateHint={locateHint}
        revalidateLabel={validateLabel}
        busy={busy === "validate" || busy === "save"}
        onRevalidate={() => void validate()}
        rowAction={optOut.action}
        editorRef={editorRef}
      />

      {optOut.dialog}

      <EditorDialog
        open={expanded}
        onOpenChange={setExpanded}
        title={expandedTitle(contract.data, declared)}
        toolbar={
          <>
            {stateBadge}
            {saveButton}
            {validateButton}
            <GlossaryToggle ref={dialogGlossaryButton} {...glossaryToggle} />
            {downloadButton}
          </>
        }
        notices={
          <>
            {statusChangedAlert}
            {statusLine}
            {saveAlerts}
          </>
        }
        editor={editorProps}
        editorRef={editorRef}
        around={(editor) => withGlossary(editor, true)}
      />
      <PublishDialog
        open={publishOpen}
        onOpenChange={setPublishOpen}
        contractId={contractId}
        draftId={draftId}
        declared={declared}
        latest={latest}
        documentStatus={savedStatus}
        busy={busy === "publish"}
        problem={publishProblem}
        onPublish={() => void publish()}
        onChangeStatus={
          !readOnly && statusFixed !== null && statusFixed !== saved
            ? () => {
                setPublishOpen(false);
                setBuffer(statusFixed);
                setNotice(null);
                setStatusChanged(true);
              }
            : undefined
        }
      />
      <ConflictDialog
        conflict={conflict}
        serverText={conflictText}
        text={text}
        language={language}
        keeping={busy === "keep"}
        onClose={() => {
          setConflict(null);
        }}
        onReload={() => void reloadLatest()}
        onKeep={() => void keepMine()}
      />
      <LeaveDialog blocker={blocker} />
      <ConfirmDialog
        open={discardOpen}
        onOpenChange={setDiscardOpen}
        title={`Discard draft ${declared ?? ""}?`}
        body="The draft is removed. Published versions are not affected."
        objectName="draft"
        confirmLabel="Discard draft"
        busyLabel="Discarding…"
        onConfirm={async () => {
          await api.DELETE(
            "/api/v1/contracts/contracts/{contract_id}/drafts/{draft_id}",
            {
              params: {
                path: { contract_id: contractId, draft_id: draftId },
                header: { "If-Match": etag ?? meta.data.etag },
              },
            },
          );
          leaving.current = true;
          await queryClient.invalidateQueries({
            queryKey: contractKeys.drafts(contractId),
          });
          await navigate({
            to: "/contracts/$contractId/drafts",
            params: { contractId },
          });
        }}
      />
    </section>
  );
}
