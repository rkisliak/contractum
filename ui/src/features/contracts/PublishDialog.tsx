// The pre-publish dialog (D-UI-10-04): the declared version, the current Latest and a one-line
// diff summary against it (fetched when the dialog opens). A declared bump below the required one
// is flagged but never blocks: the server gate decides. The confirm reads "Publish 1.3.0".
// When the saved document's ODCS `status` is not `active`, a warning is the first thing in the body,
// above the intro sentence, and the first part of the dialog's description. A released
// version (a declared semver without a prerelease part) needs `status: active`, so Publish stays
// disabled; a prerelease (a Preview) may keep its status after an explicit acknowledgement. Both
// offer "Change status to active", which rewrites only the status value in the editor buffer and
// leaves saving to the user. The server's publish gate still decides.
import { useQuery } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { parse } from "yaml";
import { Alert } from "@/components/Alert";
import { Badge } from "@/components/Badge";
import { Button } from "@/components/Button";
import { Dialog } from "@/components/Dialog";
import { Checkbox } from "@/components/form";
import { ProblemAlert } from "@/components/ProblemAlert";
import type { Problem } from "@/api/problem";
import type { paths } from "@/api/schema.gen";
import { useApi } from "./api";
import { publishStatusCopy } from "./copy";
import styles from "./Contracts.module.css";

const RANK: Record<string, number> = { none: 0, patch: 1, minor: 2, major: 3 };

export function declaredBump(
  from: string | null | undefined,
  to: string | null | undefined,
): string | null {
  const parse = (value: string | null | undefined) =>
    value
      ? /^(\d+)\.(\d+)\.(\d+)/.exec(value)?.slice(1).map(Number)
      : undefined;
  const a = parse(from);
  const b = parse(to);
  if (!a || !b) return null;
  if ((b[0] ?? 0) > (a[0] ?? 0)) return "major";
  if ((b[1] ?? 0) > (a[1] ?? 0)) return "minor";
  if ((b[2] ?? 0) > (a[2] ?? 0)) return "patch";
  return "none";
}

/** True when a semver has a prerelease part (`1.2.0-rc.1`); build metadata (`+b1`) is not one. */
export function isPrerelease(semver: string | null | undefined): boolean {
  return semver ? /^\d+\.\d+\.\d+-/.test(semver) : false;
}

/**
 * The ODCS `status` of a document as text. `undefined`: nothing to judge (no text, not parseable,
 * or not a mapping). `null`: the document sets no status. Otherwise the value as a string.
 */
export function documentStatus(
  text: string | null | undefined,
): string | null | undefined {
  if (!text?.trim()) return undefined;
  let root: unknown;
  try {
    root = parse(text);
  } catch {
    return undefined;
  }
  if (root === null || typeof root !== "object" || Array.isArray(root)) {
    return undefined;
  }
  const record = root as Record<string, unknown>;
  if (!("status" in record)) return null;
  const value = record.status;
  if (value === null || value === undefined) return null;
  return typeof value === "string" ||
    typeof value === "number" ||
    typeof value === "boolean"
    ? String(value)
    : JSON.stringify(value);
}

function StatusWarning({
  status,
  released,
  canChange,
  acknowledged,
  onAcknowledge,
}: Readonly<{
  status: string | null;
  released: boolean;
  canChange: boolean;
  acknowledged: boolean;
  onAcknowledge: (acknowledged: boolean) => void;
}>) {
  if (released)
    return (
      <Alert intent="warning" title={publishStatusCopy.releasedTitle}>
        {publishStatusCopy.says(status)}{" "}
        {publishStatusCopy.releasedFix(canChange)}
      </Alert>
    );
  return (
    <Alert
      intent="warning"
      title={publishStatusCopy.previewTitle(status)}
      action={
        <Checkbox
          id="publish-status-acknowledged"
          label={publishStatusCopy.acknowledge(status)}
          checked={acknowledged}
          onChange={(event) => {
            onAcknowledge(event.target.checked);
          }}
        />
      }
    >
      {publishStatusCopy.previewRisk(status)}
    </Alert>
  );
}

function VersionFacts({
  declared,
  latest,
  children,
}: Readonly<{
  declared: string | null;
  latest: string | null;
  children: ReactNode;
}>) {
  return (
    <dl className={styles.facts}>
      <dt>Declared version</dt>
      <dd>
        <span className={styles.ident}>{declared ?? "Not set"}</span>
      </dd>
      <dt>Current Latest</dt>
      <dd>
        {latest ? (
          <span className={styles.ident}>{latest}</span>
        ) : (
          "None: this becomes the Latest"
        )}
      </dd>
      {children}
    </dl>
  );
}

type DiffSummary =
  paths["/api/v1/contracts/contracts/{contract_id}/diff"]["get"]["responses"][200]["content"]["application/json"];

/** The one-line diff against the Latest. */
function ChangesSummary({
  pending,
  summary,
  required,
}: Readonly<{
  pending: boolean;
  summary: DiffSummary | null | undefined;
  required: string | null;
}>) {
  if (pending) return "Comparing…";
  if (!summary) return "Comparison unavailable";
  const needed = required === "none" ? "no" : `a ${required ?? ""}`;
  return (
    <span className={styles.badges}>
      <Badge intent={required === "major" ? "danger" : "neutral"}>
        Needs {needed} bump
      </Badge>
      <span>
        {String(summary.counts.breaking ?? 0)} breaking,{" "}
        {String(summary.counts.warning ?? 0)} warning,{" "}
        {String(summary.counts.info ?? 0)} info
      </span>
    </span>
  );
}

/** Whether the declared bump is below the one the changes need (flagged, never blocking). */
function isBumpTooSmall(required: string | null, bump: string | null) {
  if (required === null || bump === null) return false;
  return (RANK[bump] ?? 0) < (RANK[required] ?? 0);
}

export function PublishDialog({
  open,
  onOpenChange,
  contractId,
  draftId,
  declared,
  latest,
  documentStatus: status,
  busy,
  problem,
  onPublish,
  onChangeStatus,
}: Readonly<{
  open: boolean;
  onOpenChange: (open: boolean) => void;
  contractId: string;
  draftId: string;
  declared: string | null;
  latest: string | null;
  /** `documentStatus(saved)`: undefined when unknown, null when the document sets none. */
  documentStatus: string | null | undefined;
  busy: boolean;
  problem: Problem | null;
  onPublish: () => void;
  /** Rewrites the buffer's status to `active` and closes the dialog; absent when not possible. */
  onChangeStatus?: () => void;
}>) {
  const api = useApi();
  // The acknowledgement starts unticked every time the dialog opens.
  const [acknowledged, setAcknowledged] = useState(false);
  const [wasOpen, setWasOpen] = useState(open);
  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) setAcknowledged(false);
  }
  const diff = useQuery({
    queryKey: ["contract", contractId, "publish-diff", draftId],
    enabled: open && latest !== null,
    queryFn: async () => {
      const { data } = await api.GET(
        "/api/v1/contracts/contracts/{contract_id}/diff",
        {
          params: {
            path: { contract_id: contractId },
            query: { from: "latest", to: draftId, limit: 1 },
          },
        },
      );
      return data ?? null;
    },
    retry: false,
  });
  const required = diff.data?.required_bump ?? null;
  const bump = declaredBump(latest, declared);
  const tooSmall = isBumpTooSmall(required, bump);
  const label = declared ? `Publish ${declared}` : "Publish draft";
  // The status to warn about: undefined when there is nothing to judge or it is `active`.
  const risk = status === "active" ? undefined : status;
  const statusRisk = risk !== undefined;
  const released = !isPrerelease(declared);
  const publishBlocked = statusRisk && (released || !acknowledged);
  const intro =
    "The publish gate validates the saved draft against every mandatory and attached rule set. Nothing is published if it fails.";
  const statusWarning =
    risk === undefined ? null : (
      <StatusWarning
        status={risk}
        released={released}
        canChange={onChangeStatus !== undefined}
        acknowledged={acknowledged}
        onAcknowledge={setAcknowledged}
      />
    );
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title={`${label}?`}
      // The warning leads the description (spaced like body blocks), so it is the first thing
      // seen and the first thing a screen reader announces, before the intro sentence.
      description={
        statusWarning ? (
          <>
            {statusWarning}
            <p>{intro}</p>
          </>
        ) : (
          intro
        )
      }
      footer={
        <>
          <Button
            variant="secondary"
            size="small"
            onClick={() => {
              onOpenChange(false);
            }}
          >
            Keep editing
          </Button>
          {statusRisk && onChangeStatus ? (
            <Button
              variant="outline-brand"
              size="small"
              onClick={onChangeStatus}
            >
              {publishStatusCopy.changeToActive}
            </Button>
          ) : null}
          <Button
            variant="primary"
            size="small"
            busy={busy}
            busyLabel="Publishing…"
            disabled={publishBlocked}
            onClick={onPublish}
          >
            {label}
          </Button>
        </>
      }
    >
      <div className={styles.stackTight}>
        <VersionFacts declared={declared} latest={latest}>
          {latest ? (
            <>
              <dt>Changes</dt>
              <dd>
                <ChangesSummary
                  pending={diff.isPending}
                  summary={diff.data}
                  required={required}
                />
              </dd>
            </>
          ) : null}
        </VersionFacts>
        {tooSmall ? (
          <Alert intent="warning">
            This change needs a {required} bump; you declared {bump}. The gate
            decides whether it can publish.
          </Alert>
        ) : null}
        {latest ? (
          <p className={styles.muted}>
            A new version above the Latest publishes as a Preview; promote it to
            make it the Latest.
          </p>
        ) : null}
        {problem ? <ProblemAlert problem={problem} context="action" /> : null}
      </div>
    </Dialog>
  );
}
