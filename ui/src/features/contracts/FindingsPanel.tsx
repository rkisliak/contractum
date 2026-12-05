// The findings panel (D-UI-09-14, D-UI-10-05): severity as a text label plus an icon, the
// source (ODCS schema, platform check, or rule set and key), the message and the JSON pointer.
// Findings are grouped Blocking, Warnings, Info. A row whose pointer maps into the buffer has a
// "Go to line N" button that moves the editor cursor there.
import { AlertOctagon, AlertTriangle, Info } from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { useState, type ReactNode } from "react";
import { Alert } from "@/components/Alert";
import { Badge, type BadgeIntent } from "@/components/Badge";
import { Button } from "@/components/Button";
import type { TextRange } from "@/features/editor/pointerMap";
import { GROUP_LABEL, type FindingGroup, type UnifiedFinding } from "./report";
import styles from "./Contracts.module.css";

const GROUP_ICON: Record<FindingGroup, LucideIcon> = {
  blocking: AlertOctagon,
  warning: AlertTriangle,
  info: Info,
};

const GROUP_INTENT: Record<FindingGroup, BadgeIntent> = {
  blocking: "danger",
  warning: "warning",
  info: "neutral",
};

// Findings computed for text that has since changed are not the current text's findings: they get
// their own wording, so nothing is labelled "Blocking" for a buffer it was not computed for.
const STALE_GROUP_LABEL: Record<FindingGroup, string> = {
  blocking: "Earlier errors",
  warning: "Earlier warnings",
  info: "Earlier info",
};

export type StaleFindings = {
  /** The revision the findings were computed for. */
  revision: number;
  /** Runs the page's save-and-validate (or validate) handler; the action is omitted without it. */
  onRevalidate?: () => void;
  revalidateLabel?: string;
  busy?: boolean;
};

export function FindingsPanel({
  findings,
  locate,
  onReveal,
  heading = "Findings",
  stale,
  live = [],
  liveLocate,
  rowAction,
}: Readonly<{
  findings: UnifiedFinding[];
  locate?: (pointer: string) => TextRange | null;
  onReveal?: (range: TextRange) => void;
  heading?: string;
  /** Set when the buffer changed after these results were computed (quick 261119-wk8). */
  stale?: StaleFindings;
  /**
   * Rows computed in the browser for the current text (the glossary hints). They are listed in
   * their group, never greyed or collapsed with stale results, and never decide what blocks.
   */
  live?: UnifiedFinding[];
  /** Locates the live rows' pointers (they belong to the current text, not the report's). */
  liveLocate?: (pointer: string) => TextRange | null;
  /** An extra control under a report row's message (the glossary opt-out); null for none. */
  rowAction?: (finding: UnifiedFinding) => ReactNode;
}>) {
  const [showPrevious, setShowPrevious] = useState(false);
  const collapsed = stale !== undefined && !showPrevious;
  const row: RenderRow = (finding, find, report = false) => (
    <FindingRow
      key={finding.id}
      finding={finding}
      locate={find}
      onReveal={onReveal}
      action={report ? rowAction?.(finding) : null}
    />
  );
  const separateLive = stale !== undefined || findings.length === 0;
  return (
    <section className={styles.findings} aria-label={heading}>
      <h2 className={styles.sectionHeading}>{heading}</h2>
      {stale ? (
        <StaleNotice
          stale={stale}
          showPrevious={showPrevious}
          onToggle={() => {
            setShowPrevious((value) => !value);
          }}
        />
      ) : null}
      {separateLive ? (
        <LiveGroups live={live} liveLocate={liveLocate} row={row} />
      ) : null}
      {collapsed ? null : (
        <ReportGroups
          findings={findings}
          locate={locate}
          stale={stale !== undefined}
          live={live}
          liveLocate={liveLocate}
          row={row}
        />
      )}
    </section>
  );
}

const GROUPS: FindingGroup[] = ["blocking", "warning", "info"];

type Locate = (pointer: string) => TextRange | null;

type RenderRow = (
  finding: UnifiedFinding,
  find: Locate | undefined,
  report?: boolean,
) => ReactNode;

function StaleNotice({
  stale,
  showPrevious,
  onToggle,
}: Readonly<{
  stale: StaleFindings;
  showPrevious: boolean;
  onToggle: () => void;
}>) {
  return (
    <>
      <Alert
        intent="warning"
        action={
          stale.onRevalidate ? (
            <Button
              variant="secondary"
              size="small"
              busy={stale.busy}
              busyLabel="Validating…"
              onClick={stale.onRevalidate}
            >
              {stale.revalidateLabel ?? "Save and validate"}
            </Button>
          ) : undefined
        }
      >
        These findings are for revision {String(stale.revision)}. Save and
        validate to check the current text.
      </Alert>
      <div>
        <Button
          variant="ghost"
          size="small"
          aria-expanded={showPrevious}
          onClick={onToggle}
        >
          {showPrevious ? "Hide previous findings" : "Show previous findings"}
        </Button>
      </div>
    </>
  );
}

// Live rows on their own, under the normal group labels: before any report, or beside stale
// results (which keep their own "Earlier" groups).
function LiveGroups({
  live,
  liveLocate,
  row,
}: Readonly<{
  live: UnifiedFinding[];
  liveLocate: Locate | undefined;
  row: RenderRow;
}>) {
  return GROUPS.map((group) => {
    const rows = live.filter((finding) => finding.group === group);
    if (rows.length === 0) return null;
    return (
      <FindingGroupTable
        key={`live-${group}`}
        group={group}
        label={GROUP_LABEL[group]}
        count={rows.length}
      >
        {rows.map((finding) => row(finding, liveLocate))}
      </FindingGroupTable>
    );
  });
}

/** The report's rows by group; the live rows join them unless they are listed on their own. */
function ReportGroups({
  findings,
  locate,
  stale,
  live,
  liveLocate,
  row,
}: Readonly<{
  findings: UnifiedFinding[];
  locate: Locate | undefined;
  stale: boolean;
  live: UnifiedFinding[];
  liveLocate: Locate | undefined;
  row: RenderRow;
}>) {
  if (findings.length === 0) {
    if (live.length > 0 && !stale) return null;
    return (
      <p className={styles.muted}>
        {stale
          ? "The earlier results had no findings."
          : "No findings. Every check passed."}
      </p>
    );
  }
  const labels = stale ? STALE_GROUP_LABEL : GROUP_LABEL;
  return GROUPS.map((group) => {
    const rows = findings.filter((finding) => finding.group === group);
    // With findings, the live rows are listed on their own only beside stale results.
    const extra = stale
      ? []
      : live.filter((finding) => finding.group === group);
    if (rows.length + extra.length === 0) return null;
    return (
      <FindingGroupTable
        key={group}
        group={group}
        label={labels[group]}
        count={rows.length + extra.length}
        stale={stale}
      >
        {rows.map((finding) => row(finding, locate, true))}
        {extra.map((finding) => row(finding, liveLocate))}
      </FindingGroupTable>
    );
  });
}

function FindingGroupTable({
  group,
  label,
  count,
  stale = false,
  children,
}: Readonly<{
  group: FindingGroup;
  label: string;
  count: number;
  stale?: boolean;
  children: ReactNode;
}>) {
  return (
    <div data-group={group} className={stale ? styles.staleGroup : undefined}>
      <h3 className={styles.groupHeading}>
        {label} ({count})
      </h3>
      <div className={styles.tableScroll}>
        <table className={styles.findingTable}>
          <thead>
            <tr>
              <th scope="col">Severity</th>
              <th scope="col">Source</th>
              <th scope="col">Message</th>
              <th scope="col">Location</th>
            </tr>
          </thead>
          <tbody>{children}</tbody>
        </table>
      </div>
    </div>
  );
}

function pointerLabel(pointer: string | null): string {
  if (pointer === null) return "location unavailable";
  return pointer === "" ? "/ (document)" : pointer;
}

const MARKER_SEVERITY = {
  blocking: "error",
  warning: "warning",
  info: "info",
} as const;

function FindingRow({
  finding,
  locate,
  onReveal,
  action,
}: Readonly<{
  finding: UnifiedFinding;
  locate?: (pointer: string) => TextRange | null;
  onReveal?: (range: TextRange) => void;
  action?: ReactNode;
}>) {
  const range =
    finding.pointer !== null && locate ? locate(finding.pointer) : null;
  return (
    <tr>
      <td>
        <Badge
          intent={GROUP_INTENT[finding.group]}
          icon={GROUP_ICON[finding.group]}
        >
          {finding.severity}
        </Badge>
      </td>
      <td>
        {finding.source}
        {finding.ruleKey ? (
          <>
            <br />
            <code className={styles.mono}>{finding.ruleKey}</code>
          </>
        ) : null}
        {finding.mode === "warn" ? (
          <>
            <br />
            <span className={styles.muted}>
              {finding.paused ? "paused, does not block" : "warn mode"}
            </span>
          </>
        ) : null}
      </td>
      <td>
        <div>
          {range?.atParent ? "(at parent) " : ""}
          {finding.message}
        </div>
        {action ? <div>{action}</div> : null}
      </td>
      <td>
        <code className={styles.mono}>{pointerLabel(finding.pointer)}</code>
        {range && onReveal ? (
          <div>
            <Button
              variant="ghost"
              size="small"
              onClick={() => {
                onReveal(range);
              }}
            >
              Go to line {range.line}
            </Button>
          </div>
        ) : null}
        {!range && finding.pointer !== null && locate ? (
          <div className={styles.muted}>location unavailable</div>
        ) : null}
      </td>
    </tr>
  );
}

function markerMessage(finding: UnifiedFinding): string {
  const rule = finding.ruleKey ? ` · ${finding.ruleKey}` : "";
  return `${finding.source}${rule}: ${finding.message}`;
}

export function markersFor(
  findings: UnifiedFinding[],
  locate: (pointer: string) => TextRange | null,
) {
  return findings.flatMap((finding) => {
    if (finding.pointer === null) return [];
    const range = locate(finding.pointer);
    if (!range) return [];
    return [
      {
        line: range.line,
        column: range.column,
        endLine: range.endLine,
        endColumn: range.endColumn,
        severity: MARKER_SEVERITY[finding.group],
        message: markerMessage(finding),
      },
    ];
  });
}
