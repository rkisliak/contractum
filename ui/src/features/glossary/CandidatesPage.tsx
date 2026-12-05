// /glossary/candidates: the candidate terms the caller may see, for stewards. One State row
// (Open, Dismissed, Promoted, Merged; `?state=`, Open when absent) and "Search candidates"
// (`?q=`, 300 ms debounce) filter a keyset list with "Show more candidates" and no total. Columns:
// Candidate (the label linking to the evidence page), Inferred type, Sample keys (up to five) and
// State; below 768px the type and the state follow under the label. The server lists a candidate
// only through evidence the caller may read, and every name renders as plain text. "Upload source"
// (for callers who curate the glossary somewhere) opens the candidate source upload.
import { Link } from "@tanstack/react-router";
import { SearchX, Sparkles, Upload } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import type { GlossaryCandidateItem } from "@/api/types";
import { Badge, type BadgeIntent } from "@/components/Badge";
import { Button } from "@/components/Button";
import { DataTable, type Column } from "@/components/DataTable";
import { TextField } from "@/components/form";
import { PageHeader } from "@/components/PageHeader";
import { ProblemAlert } from "@/components/ProblemAlert";
import { SegmentedControl } from "@/components/SegmentedControl";
import { EmptyState, Skeleton } from "@/components/states";
import gov from "@/features/governance/gov.module.css";
import { cx } from "@/lib/cx";
import { problemOf } from "@/lib/unexpected";
import { useCandidateList, type CandidateListParams } from "./api";
import { CandidateSourceDialog } from "./CandidateSourceDialog";
import { glossaryCopy } from "./copy";
import { useCuratableFolderIds } from "./ImportDialog";
import { Chips } from "./TermOverview";
import styles from "./Candidates.module.css";
import glossaryStyles from "./glossary.module.css";

const copy = glossaryCopy.candidates;

export type CandidateState = CandidateListParams["state"];
export const CANDIDATE_STATES: readonly CandidateState[] = [
  "open",
  "dismissed",
  "promoted",
  "merged",
];
/** The API's limit on the search text. */
export const MAX_CANDIDATE_SEARCH = 200;
/** The queue shows at most this many sample keys per candidate. */
export const SAMPLE_KEYS_SHOWN = 5;
const SEARCH_DEBOUNCE_MS = 300;

export type CandidateSearch = { state?: CandidateState; q?: string };

/**
 * `?state=&q=`: an unknown state and an empty search are undefined (Open and no search), and the
 * search text is trimmed and cut to the API's limit.
 */
export function validateCandidateSearch(
  raw: Record<string, unknown>,
): CandidateSearch {
  const state = CANDIDATE_STATES.find((value) => value === raw.state);
  const q =
    typeof raw.q === "string"
      ? raw.q.trim().slice(0, MAX_CANDIDATE_SEARCH)
      : "";
  return {
    state: state === "open" ? undefined : state,
    q: q === "" ? undefined : q,
  };
}

const STATE_INTENT: Record<CandidateState, BadgeIntent> = {
  open: "brand",
  promoted: "success",
  dismissed: "neutral",
  merged: "neutral",
};

/** The candidate's state as a badge. */
export function CandidateStateBadge({
  state,
}: Readonly<{ state: CandidateState }>) {
  return <Badge intent={STATE_INTENT[state]}>{copy.states[state]}</Badge>;
}

function typeText(type: string | null): string {
  return type ?? copy.noType;
}

function CandidateCell({ row }: Readonly<{ row: GlossaryCandidateItem }>) {
  return (
    <div className={glossaryStyles.termCell}>
      <Link
        to="/glossary/candidates/$candidateId"
        params={{ candidateId: row.id }}
        className={cx(gov.rowLink, glossaryStyles.termName)}
      >
        {row.label}
      </Link>
      <span className={styles.phoneDetails}>
        <span className={glossaryStyles.matched}>
          {typeText(row.logical_type)}
        </span>
        <CandidateStateBadge state={row.state} />
      </span>
    </div>
  );
}

export function CandidatesPage({
  search,
  onSearchChange,
}: Readonly<{
  search: CandidateSearch;
  onSearchChange: (next: CandidateSearch) => void;
}>) {
  const ids = useId();
  const state = search.state ?? "open";
  const q = search.q ?? "";
  const list = useCandidateList(q === "" ? { state } : { state, q });
  // "Upload source" shows for callers who curate the glossary somewhere; the API decides again.
  const curatable = useCuratableFolderIds();
  const [uploadOpen, setUploadOpen] = useState(false);

  // The search box applies 300 ms after the last key, or at once on Enter.
  const [draft, setDraft] = useState(q);
  const timer = useRef<number | undefined>(undefined);
  useEffect(
    () => () => {
      window.clearTimeout(timer.current);
    },
    [],
  );
  const currentSearch = useRef(search);
  useEffect(() => {
    currentSearch.current = search;
  });
  function update(next: Partial<CandidateSearch>) {
    window.clearTimeout(timer.current);
    onSearchChange({ ...currentSearch.current, ...next });
  }
  function applySearch(value: string) {
    update({ q: value.trim() || undefined });
  }

  const columns: Column<GlossaryCandidateItem>[] = [
    {
      id: "candidate",
      header: copy.candidate,
      rowHeader: true,
      cell: (row) => <CandidateCell row={row} />,
    },
    {
      id: "type",
      header: copy.inferredType,
      hideBelow: 768,
      cell: (row) => typeText(row.logical_type),
    },
    {
      id: "keys",
      header: copy.sampleKeys,
      hideBelow: 768,
      cell: (row) =>
        row.sample_keys.length === 0 ? null : (
          <Chips values={row.sample_keys.slice(0, SAMPLE_KEYS_SHOWN)} />
        ),
    },
    {
      id: "state",
      header: copy.state,
      hideBelow: 768,
      nowrap: true,
      cell: (row) => <CandidateStateBadge state={row.state} />,
    },
  ];

  let body;
  if (list.error)
    body = (
      <ProblemAlert problem={problemOf(list.error)} onRetry={list.refetch} />
    );
  else if (list.isPending) body = <Skeleton label={copy.loading} rows={4} />;
  else if (list.rows.length === 0)
    body =
      q === "" ? (
        <EmptyState
          icon={Sparkles}
          heading={copy.emptyHeading[state]}
          body={copy.emptyBody}
        />
      ) : (
        <EmptyState
          icon={SearchX}
          heading={copy.noMatchHeading(q)}
          body={copy.noMatchBody}
          action={
            <Button
              variant="secondary"
              size="small"
              onClick={() => {
                setDraft("");
                update({ q: undefined });
              }}
            >
              {copy.clearSearch}
            </Button>
          }
        />
      );
  else
    body = (
      <DataTable
        caption={copy.caption}
        captionHidden
        columns={columns}
        rows={list.rows}
        getRowId={(row) => row.id}
        loadMore={{
          hasMore: list.hasMore,
          isLoadingMore: list.isLoadingMore,
          onLoadMore: list.loadMore,
          error: list.pageError,
          label: copy.loadMore,
          busyLabel: copy.loadingMore,
        }}
      />
    );

  return (
    <>
      <PageHeader
        title={copy.title}
        description={copy.description}
        breadcrumbs={[
          { label: "Home", to: "/" },
          { label: glossaryCopy.title, to: "/glossary/terms" },
        ]}
        actions={
          curatable !== undefined && curatable.size > 0 ? (
            <Button
              variant="primary"
              size="small"
              icon={Upload}
              onClick={() => {
                setUploadOpen(true);
              }}
            >
              {glossaryCopy.candidateSource.action}
            </Button>
          ) : null
        }
      />
      <CandidateSourceDialog open={uploadOpen} onOpenChange={setUploadOpen} />
      <div className={styles.stack}>
        <form
          role="search"
          aria-label={copy.toolbarLabel}
          className={styles.toolbar}
          onSubmit={(event) => {
            event.preventDefault();
            applySearch(draft);
          }}
        >
          <SegmentedControl
            label={copy.stateLabel}
            options={CANDIDATE_STATES.map((value) => ({
              value,
              label: copy.states[value],
            }))}
            value={state}
            onChange={(value) => {
              update({ state: value === "open" ? undefined : value });
            }}
          />
          <div className={styles.search}>
            <TextField
              id={`${ids}-search`}
              label={copy.search}
              type="search"
              autoComplete="off"
              controlSize="small"
              maxLength={MAX_CANDIDATE_SEARCH}
              value={draft}
              onChange={(event) => {
                const value = event.target.value;
                setDraft(value);
                window.clearTimeout(timer.current);
                timer.current = window.setTimeout(() => {
                  applySearch(value);
                }, SEARCH_DEBOUNCE_MS);
              }}
            />
          </div>
        </form>
        {body}
      </div>
    </>
  );
}
