// The draft editor's Glossary panel (Phase 21 D-01, D-02): search the terms the caller may read,
// switch between Approved and Proposed terms, read one term, then insert its column at the cursor
// or link the column under the cursor. The panel only reads the visibility-trimmed term list and
// term routes, and writes into the draft only through the edit it hands to the editor (one undo
// step). From 1024px it sits beside the editor; below, it opens as a drawer over it.
import { Plus, X } from "lucide-react";
import {
  useEffect,
  useEffectEvent,
  useId,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import { Button, IconButton } from "@/components/Button";
import { Drawer } from "@/components/Drawer";
import { TextField } from "@/components/form";
import { ProblemAlert } from "@/components/ProblemAlert";
import { SegmentedControl } from "@/components/SegmentedControl";
import { EmptyState, Skeleton } from "@/components/states";
import type { DocumentLanguage } from "@/features/editor/pointerMap";
import { cx } from "@/lib/cx";
import { problemOf } from "@/lib/unexpected";
import { useTermList, type TermListParams } from "../api";
import { glossaryCopy } from "../copy";
import { MAX_SEARCH_LENGTH } from "../search";
import { useDebouncedValue } from "../TermForm";
import { TermBadges } from "../TermBadges";
import type { TextEdit } from "./columnEdit";
import { PickerTermDetail, type PickerEdit } from "./PickerTermDetail";
import { ProposeTermDialog, useProposableFolders } from "./ProposeTermDialog";
import styles from "./GlossaryPanel.module.css";

const copy = glossaryCopy.picker;
const SEARCH_DEBOUNCE_MS = 300;
const WIDE_QUERY = "(min-width: 1024px)";

export type PickerState = "approved" | "proposed";

function subscribeWide(onChange: () => void): () => void {
  if (typeof window.matchMedia !== "function") return () => undefined;
  const media = window.matchMedia(WIDE_QUERY);
  media.addEventListener("change", onChange);
  return () => {
    media.removeEventListener("change", onChange);
  };
}

function wideSnapshot(): boolean {
  if (typeof window.matchMedia !== "function") return true;
  return window.matchMedia(WIDE_QUERY).matches;
}

/** True from 1024px: the panel sits beside the editor instead of opening as a drawer. */
export function useWideLayout(): boolean {
  return useSyncExternalStore(subscribeWide, wideSnapshot, () => true);
}

export type GlossaryPanelProps = {
  /** The editor's buffer. */
  text: string;
  language: DocumentLanguage;
  /** The contract's folder: the propose dialog starts there when the caller may propose there. */
  folderId: string | null;
  /** The editor's cursor offset, or null before it has mounted. */
  cursorOffset: () => number | null;
  /** Applies one edit to the editor as one undo step. */
  onEdit: (edit: TextEdit) => void;
  onClose: () => void;
  /**
   * The term shown in detail (controlled): set by the editor when a column-name suggestion is
   * accepted. Leave it undefined to let the panel keep its own selection.
   */
  selectedTermId?: string | null;
  onSelectedTermChange?: (termId: string | null) => void;
};

/**
 * Passive listeners on the panel element: the pointer or the focus entering it reads the editor's
 * cursor again, and Escape inside it closes it (in a drawer, the drawer handles Escape itself).
 * The panel's controls are all native buttons and inputs; these listeners only add the shortcut.
 */
function usePanelListeners(
  node: HTMLElement | null,
  refresh: () => void,
  onEscape: (() => void) | null,
) {
  const onEnter = useEffectEvent(() => {
    refresh();
  });
  const onKey = useEffectEvent((event: KeyboardEvent) => {
    if (event.key !== "Escape" || onEscape === null) return;
    event.preventDefault();
    onEscape();
  });
  useEffect(() => {
    if (node === null) return;
    const enter = () => {
      onEnter();
    };
    const key = (event: KeyboardEvent) => {
      onKey(event);
    };
    node.addEventListener("pointerenter", enter);
    node.addEventListener("focusin", enter);
    node.addEventListener("keydown", key);
    return () => {
      node.removeEventListener("pointerenter", enter);
      node.removeEventListener("focusin", enter);
      node.removeEventListener("keydown", key);
    };
  }, [node]);
}

/** The panel's content: search, the state switch, the results or one term. */
export function GlossaryPanel({
  text,
  language,
  folderId,
  cursorOffset,
  onEdit,
  cursor,
  refresh,
  selectedTermId,
  onSelectedTermChange,
}: Omit<GlossaryPanelProps, "onClose"> & {
  cursor: number | null;
  refresh: () => void;
}) {
  const ids = useId();
  const [query, setQuery] = useState("");
  const [state, setState] = useState<PickerState>("approved");
  const [ownSelected, setOwnSelected] = useState<string | null>(null);
  const selected = selectedTermId === undefined ? ownSelected : selectedTermId;
  const setSelected = (termId: string | null) => {
    setOwnSelected(termId);
    onSelectedTermChange?.(termId);
  };
  const [status, setStatus] = useState("");
  const q = useDebouncedValue(query.trim(), SEARCH_DEBOUNCE_MS);
  const params: TermListParams = {
    ...(q ? { q } : {}),
    ...(state === "proposed" ? { state } : {}),
  };
  const list = useTermList(params);
  // Hidden, not disabled, for a caller who may propose in no folder (capabilities only hide).
  const proposable = useProposableFolders() ?? [];
  const [proposeOpen, setProposeOpen] = useState(false);

  function edit(change: PickerEdit) {
    onEdit(change.edit);
    setStatus(change.message);
    refresh();
  }

  let results: ReactNode;
  if (list.isPending) results = <Skeleton label={copy.loadingList} rows={4} />;
  else if (list.error)
    results = <ProblemAlert problem={problemOf(list.error)} />;
  else if (list.rows.length === 0)
    results = (
      <EmptyState
        level={3}
        heading={
          state === "approved"
            ? copy.emptyApprovedHeading
            : copy.emptyProposedHeading
        }
        body={copy.emptyBody}
      />
    );
  else
    results = (
      <>
        <ul className={styles.results} aria-label={copy.resultsLabel}>
          {list.rows.map((row) => (
            <li key={row.id}>
              <button
                type="button"
                className={styles.result}
                onClick={() => {
                  setSelected(row.id);
                  setStatus("");
                  refresh();
                }}
              >
                <span className={styles.resultName}>{row.name}</span>
                {row.meaning_preview ? (
                  <span
                    className={styles.resultMeaning}
                    title={row.meaning_preview}
                  >
                    {row.meaning_preview}
                  </span>
                ) : null}
                <span className={styles.resultMeta}>
                  <span>{row.logical_type}</span>
                  <TermBadges classification={row.classification} />
                </span>
              </button>
            </li>
          ))}
        </ul>
        {list.pageError ? (
          <ProblemAlert problem={problemOf(list.pageError)} />
        ) : null}
        {list.hasMore ? (
          <Button
            variant="secondary"
            size="small"
            busy={list.isLoadingMore}
            busyLabel={copy.loadingMore}
            onClick={list.loadMore}
          >
            {copy.loadMore}
          </Button>
        ) : null}
      </>
    );

  return (
    <div className={styles.body}>
      <TextField
        id={`${ids}-search`}
        label={copy.searchLabel}
        type="search"
        autoComplete="off"
        controlSize="small"
        maxLength={MAX_SEARCH_LENGTH}
        value={query}
        onChange={(event) => {
          setQuery(event.target.value);
          setSelected(null);
        }}
      />
      <SegmentedControl
        label={copy.stateLabel}
        options={[
          { value: "approved", label: copy.approved },
          { value: "proposed", label: copy.proposed },
        ]}
        value={state}
        onChange={(value) => {
          setState(value);
          setSelected(null);
        }}
      />
      {proposable.length > 0 ? (
        <>
          <Button
            variant="ghost"
            size="small"
            icon={Plus}
            className={styles.propose}
            onClick={() => {
              setProposeOpen(true);
            }}
          >
            {copy.propose}
          </Button>
          <ProposeTermDialog
            open={proposeOpen}
            onOpenChange={setProposeOpen}
            name={query.trim()}
            folderId={folderId}
            options={proposable}
            onProposed={(term) => {
              // The new term is a proposal: show it where Insert and Link are one click away.
              setState("proposed");
              setSelected(term.id);
              setStatus("");
              refresh();
            }}
          />
        </>
      ) : null}
      <output className={styles.status}>{status}</output>
      {selected === null ? (
        <>
          <p className={styles.muted}>{copy.chooseHint}</p>
          {results}
        </>
      ) : (
        <PickerTermDetail
          termId={selected}
          text={text}
          language={language}
          cursor={cursor}
          cursorOffset={cursorOffset}
          onEdit={edit}
          onBack={() => {
            setSelected(null);
          }}
        />
      )}
    </div>
  );
}

/**
 * The editor with the Glossary panel beside it (from 1024px) or in a drawer (below). The panel
 * reads the editor's cursor when the pointer or the focus enters it, so Insert and Link are
 * checked against where the author left the cursor.
 */
export function GlossaryWorkspace({
  open,
  id,
  editor,
  fill = false,
  ...panel
}: GlossaryPanelProps & {
  open: boolean;
  /** The panel's id, for the Glossary button's aria-controls. */
  id: string;
  editor: ReactNode;
  /** Fill a flex-column parent (the full-screen editor). */
  fill?: boolean;
}) {
  const wide = useWideLayout();
  const [cursor, setCursor] = useState<number | null>(() =>
    panel.cursorOffset(),
  );
  const refresh = () => {
    setCursor(panel.cursorOffset());
  };
  const body = <GlossaryPanel {...panel} cursor={cursor} refresh={refresh} />;
  const beside = open && wide;
  const [asideNode, setAsideNode] = useState<HTMLElement | null>(null);
  const [drawerNode, setDrawerNode] = useState<HTMLElement | null>(null);
  usePanelListeners(asideNode, refresh, panel.onClose);
  usePanelListeners(drawerNode, refresh, null);
  // The editor keeps one place in the tree whether the panel is open or not, so opening the panel
  // never remounts it (its undo history and cursor stay).
  return (
    <>
      <div
        className={cx(
          fill ? styles.workspaceFill : styles.workspace,
          beside && styles.withPanel,
        )}
      >
        <div className={styles.editorCell}>{editor}</div>
        {beside ? (
          <aside
            id={id}
            aria-label={copy.title}
            className={styles.panel}
            ref={setAsideNode}
          >
            <div className={styles.panelScroll}>
              <div className={styles.head}>
                <h2 className={styles.title}>{copy.title}</h2>
                <IconButton
                  icon={X}
                  size={32}
                  aria-label={copy.close}
                  onClick={panel.onClose}
                />
              </div>
              {body}
            </div>
          </aside>
        ) : null}
      </div>
      {open && !wide ? (
        <Drawer
          open
          side="end"
          title={copy.title}
          onOpenChange={(next) => {
            if (!next) panel.onClose();
          }}
        >
          <div id={id} ref={setDrawerNode}>
            {body}
          </div>
        </Drawer>
      ) : null}
    </>
  );
}
