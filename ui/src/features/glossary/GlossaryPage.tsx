// /glossary/terms: the terms the caller may see, as a search-first dictionary table. One toolbar
// row (`role="search"`): Search terms (300 ms debounce, at most 200 characters), State,
// Classification, PII, Scope and Owner, and "Clear filters" only while something differs from the
// default. Below it the A-Z strip, then the table. Every control writes its typed search param and
// keeps the others, so a view can be bookmarked and shared. Below 768px the five filters move into
// a "Filters" drawer beside the search box. Scope is a filter here, never a folder tree.
// The shared header of the list tabs offers "Propose term" and "Import terms" (below 768px Import
// terms sits in a "More actions" menu), each only to callers who may use it.
import { Ellipsis, Plus, SlidersHorizontal, Upload } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import type { ReactNode } from "react";
import { Button, ButtonLink, IconButton } from "@/components/Button";
import { Drawer } from "@/components/Drawer";
import { SelectField, TextField } from "@/components/form";
import { Menu } from "@/components/Menu";
import { PageHeader } from "@/components/PageHeader";
import { shortPrincipal, usePrincipalName } from "@/components/PrincipalName";
import { TabNav } from "@/components/Tabs";
import { holdsAny, useHeldAccess } from "@/features/access/useHeldAccess";
import {
  PrincipalPicker,
  type PickedPrincipal,
} from "@/features/admin/PrincipalPicker";
import { FolderSelect } from "@/features/folders/FolderSelect";
import { cx } from "@/lib/cx";
import { AlphabetFilter } from "./AlphabetFilter";
import { useTermList } from "./api";
import { CURATE, ImportDialog } from "./ImportDialog";
import {
  CLASSIFICATIONS,
  classificationLabel,
  glossaryCopy,
  termStateLabel,
  type Classification,
} from "./copy";
import {
  filterCount,
  isFiltered,
  MAX_SEARCH_LENGTH,
  OWNER_TYPES,
  ownerParam,
  parseOwner,
  termListParams,
  type GlossarySearch,
  type OwnerType,
  type StateFilter,
} from "./search";
import { TermTable } from "./TermTable";
import styles from "./GlossaryPage.module.css";

export type { GlossarySearch } from "./search";

const SEARCH_DEBOUNCE_MS = 300;

/**
 * The tabs of the Glossary list pages: Terms always, My proposals for proposers, Review overdue
 * for proposers and approvers (owners and data stewards), Abbreviations always (read-only without
 * glossary:curate). The tabs only hide; each list asks the API, which answers only the caller's
 * own rows.
 */
export function glossaryTabs(access: {
  propose: boolean;
  approve: boolean;
}): { to: string; label: string; exact?: boolean }[] {
  const tabs = glossaryCopy.tabs;
  return [
    { to: "/glossary/terms", label: tabs.terms },
    ...(access.propose
      ? [{ to: "/glossary/proposals", label: tabs.proposals }]
      : []),
    ...(access.propose || access.approve
      ? [{ to: "/glossary/overdue", label: tabs.overdue }]
      : []),
    { to: "/glossary/abbreviations", label: tabs.abbreviations },
  ];
}

/**
 * "Import terms" for callers who curate the glossary somewhere: a secondary button, and below
 * 768px an item of the "More actions" menu. Both open the one Import terms dialog.
 */
export function ImportTermsAction({ folder }: Readonly<{ folder?: string }>) {
  const [open, setOpen] = useState(false);
  const copy = glossaryCopy.importTerms;
  return (
    <>
      <span className={styles.wideAction}>
        <Button
          variant="secondary"
          size="small"
          icon={Upload}
          onClick={() => {
            setOpen(true);
          }}
        >
          {copy.action}
        </Button>
      </span>
      <span className={styles.phoneMenu}>
        <Menu
          trigger={
            <IconButton
              icon={Ellipsis}
              aria-label={copy.more}
              variant="ghost"
              size={36}
            />
          }
          items={[
            {
              label: copy.action,
              icon: Upload,
              onSelect: () => {
                setOpen(true);
              },
            },
          ]}
        />
      </span>
      <ImportDialog open={open} onOpenChange={setOpen} defaultFolder={folder} />
    </>
  );
}

/** "Import terms" as one button (the empty terms list), opening the same dialog. */
export function ImportTermsButton({ folder }: Readonly<{ folder?: string }>) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button
        variant="secondary"
        size="small"
        icon={Upload}
        onClick={() => {
          setOpen(true);
        }}
      >
        {glossaryCopy.importTerms.action}
      </Button>
      <ImportDialog open={open} onOpenChange={setOpen} defaultFolder={folder} />
    </>
  );
}

/**
 * The header every Glossary list page shares: the "Glossary" PageHeader with "Propose term" for
 * proposers and "Import terms" for curators (or the tab's own actions), the tabs under it, then
 * the tab's own description (Review overdue and Abbreviations have one).
 */
export function GlossaryListHeader({
  documentTitle,
  description,
  proposeFolder,
  actions,
}: Readonly<{
  /** The browser tab title of a tab other than Terms ("My proposals"). */
  documentTitle?: string;
  /** The tab's description, under the tabs. */
  description?: string;
  /** The Scope filter's folder, preselected in the form "Propose term" opens. */
  proposeFolder?: string;
  /**
   * The tab's own header actions in place of Propose term and Import terms (Abbreviations); null
   * for none.
   */
  actions?: ReactNode;
}>) {
  const held = useHeldAccess();
  const propose =
    held.data !== undefined && holdsAny(held.data, "glossary:propose");
  const approve =
    held.data !== undefined && holdsAny(held.data, "glossary:approve");
  const curate = held.data !== undefined && holdsAny(held.data, CURATE);
  const termActions =
    propose || curate ? (
      <>
        {propose ? <ProposeTermLink folder={proposeFolder} /> : null}
        {curate ? <ImportTermsAction folder={proposeFolder} /> : null}
      </>
    ) : undefined;
  return (
    <>
      <PageHeader
        title={glossaryCopy.title}
        documentTitle={documentTitle}
        description={glossaryCopy.description}
        // A tab other than Terms reads Home > Glossary > {tab}.
        breadcrumbs={[
          { label: "Home", to: "/" },
          ...(documentTitle
            ? [{ label: glossaryCopy.title, to: "/glossary/terms" }]
            : []),
        ]}
        actions={actions === undefined ? termActions : (actions ?? undefined)}
      />
      <TabNav
        label={glossaryCopy.tabs.label}
        items={glossaryTabs({ propose, approve })}
      />
      {description ? (
        <p className={styles.tabDescription}>{description}</p>
      ) : null}
    </>
  );
}

/** "Propose term": opens the form, with a folder preselected when one is given. */
export function ProposeTermLink({ folder }: Readonly<{ folder?: string }>) {
  return (
    <ButtonLink
      variant="primary"
      size="small"
      icon={Plus}
      to="/glossary/terms/new"
      search={{ folder }}
    >
      {glossaryCopy.form.proposeTerm}
    </ButtonLink>
  );
}

/** The five filters (State to Owner), as the toolbar and the drawer edit them. */
type Filters = Pick<
  GlossarySearch,
  "state" | "classification" | "pii" | "folder" | "owner"
>;

const NO_FILTERS: Filters = {
  state: undefined,
  classification: undefined,
  pii: undefined,
  folder: undefined,
  owner: undefined,
};

function filtersOf(search: GlossarySearch): Filters {
  return {
    state: search.state,
    classification: search.classification,
    pii: search.pii,
    folder: search.folder,
    owner: search.owner,
  };
}

/**
 * The owner as the picker shows it: the one just picked (its name is known), else the id from the
 * URL with its display name once identity answers.
 */
function useOwnerValue(
  owner: string | undefined,
  picked: PickedPrincipal | null,
): PickedPrincipal | null {
  const parsed = parseOwner(owner);
  const name = usePrincipalName(parsed?.type === "user" ? parsed.id : null);
  if (parsed === null) return null;
  if (picked?.type === parsed.type && picked.id === parsed.id) return picked;
  return {
    type: parsed.type,
    id: parsed.id,
    label: name ?? shortPrincipal(parsed.id),
  };
}

function FilterFields({
  idPrefix,
  filters,
  onChange,
  readsAll,
  picked,
  onPick,
  fieldClass,
  ownerClass,
}: Readonly<{
  idPrefix: string;
  filters: Filters;
  onChange: (next: Partial<Filters>) => void;
  /** The caller reads proposals somewhere: Proposed and Rejected are offered. */
  readsAll: boolean;
  picked: PickedPrincipal | null;
  onPick: (value: PickedPrincipal | null) => void;
  fieldClass: string | undefined;
  ownerClass: string | undefined;
}>) {
  const ownerValue = useOwnerValue(filters.owner, picked);
  const offered: string[] = readsAll
    ? ["approved", "proposed", "deprecated", "rejected"]
    : ["approved", "deprecated"];
  // A state set in a shared URL stays shown, so the select never claims another filter.
  const current = filters.state ?? "approved";
  if (current !== "any" && !offered.includes(current)) offered.push(current);
  return (
    <>
      <div className={fieldClass}>
        <SelectField
          id={`${idPrefix}-state`}
          label={glossaryCopy.filters.state}
          controlSize="small"
          value={current}
          options={[
            ...offered.map((state) => ({
              value: state,
              label: termStateLabel(state),
            })),
            { value: "any", label: glossaryCopy.filters.anyState },
          ]}
          onChange={(event) => {
            const value = event.target.value;
            onChange({
              state: value === "approved" ? undefined : (value as StateFilter),
            });
          }}
        />
      </div>
      <div className={fieldClass}>
        <SelectField
          id={`${idPrefix}-classification`}
          label={glossaryCopy.filters.classification}
          controlSize="small"
          placeholder={glossaryCopy.filters.anyClassification}
          value={filters.classification ?? ""}
          options={CLASSIFICATIONS.map((value) => ({
            value,
            label: classificationLabel(value),
          }))}
          onChange={(event) => {
            onChange({
              classification:
                (event.target.value as Classification | "") || undefined,
            });
          }}
        />
      </div>
      <div className={fieldClass}>
        <SelectField
          id={`${idPrefix}-pii`}
          label={glossaryCopy.filters.pii}
          controlSize="small"
          placeholder={glossaryCopy.filters.piiAny}
          value={filters.pii ?? ""}
          options={[
            { value: "yes", label: glossaryCopy.filters.piiOnly },
            { value: "no", label: glossaryCopy.filters.piiNone },
          ]}
          onChange={(event) => {
            onChange({
              pii: (event.target.value as "yes" | "no" | "") || undefined,
            });
          }}
        />
      </div>
      <div className={fieldClass}>
        <FolderSelect
          id={`${idPrefix}-scope`}
          label={glossaryCopy.filters.scope}
          placeholder={glossaryCopy.filters.anyFolder}
          rootLabel={glossaryCopy.companyWide}
          value={filters.folder ?? ""}
          onChange={(folder) => {
            onChange({ folder: folder || undefined });
          }}
        />
      </div>
      <div className={ownerClass}>
        <PrincipalPicker
          types={[...OWNER_TYPES]}
          compact={{
            label: glossaryCopy.filters.owner,
            placeholder: glossaryCopy.filters.anyone,
          }}
          value={ownerValue}
          onChange={(value) => {
            onPick(value);
            onChange({
              owner:
                value === null
                  ? undefined
                  : ownerParam(value.type as OwnerType, value.id),
            });
          }}
        />
      </div>
    </>
  );
}

export function GlossaryPage({
  search,
  onSearchChange,
}: Readonly<{
  search: GlossarySearch;
  onSearchChange: (next: GlossarySearch) => void;
}>) {
  const ids = useId();
  const q = search.q ?? "";
  const [draft, setDraft] = useState(q);
  const timer = useRef<number | undefined>(undefined);
  // A pending debounced search must not fire after the page is left (a term opened within the
  // debounce window), or it would navigate back to the list.
  useEffect(
    () => () => {
      window.clearTimeout(timer.current);
    },
    [],
  );
  // The debounced search applies 300 ms later: it must merge with the filters current then, not
  // with the ones of the render that scheduled it.
  const currentSearch = useRef(search);
  useEffect(() => {
    currentSearch.current = search;
  });
  function update(next: Partial<GlossarySearch>) {
    window.clearTimeout(timer.current);
    onSearchChange({ ...currentSearch.current, ...next });
  }
  function applySearch(value: string) {
    update({ q: value.trim() || undefined });
  }
  function clearAll() {
    setDraft("");
    window.clearTimeout(timer.current);
    onSearchChange({});
  }

  // The owner just picked, so its name shows at once (a URL only carries the id).
  const [picked, setPicked] = useState<PickedPrincipal | null>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [drawerFilters, setDrawerFilters] = useState<Filters>(NO_FILTERS);

  const held = useHeldAccess();
  const canPropose =
    held.data !== undefined && holdsAny(held.data, "glossary:propose");
  const readsAll =
    held.data !== undefined && holdsAny(held.data, "glossary:read");
  const canCurate = held.data !== undefined && holdsAny(held.data, CURATE);

  const list = useTermList(termListParams(search));
  const filtered = isFiltered(search);
  const count = filterCount(search);
  // "Propose term" opens the form with the Scope filter's folder preselected; "Import terms"
  // preselects it in the dialog.
  const emptyActions =
    canPropose || canCurate ? (
      <span className={styles.emptyActions}>
        {canPropose ? <ProposeTermLink folder={search.folder} /> : null}
        {canCurate ? <ImportTermsButton folder={search.folder} /> : null}
      </span>
    ) : undefined;
  const clearButton = (
    <Button variant="ghost" size="small" onClick={clearAll}>
      {glossaryCopy.clearFilters}
    </Button>
  );

  return (
    <>
      <GlossaryListHeader proposeFolder={search.folder} />
      <div className={styles.stack}>
        <div className={styles.toolbarFrame}>
          <form
            role="search"
            aria-label={glossaryCopy.toolbarLabel}
            className={styles.toolbar}
            onSubmit={(event) => {
              event.preventDefault();
              applySearch(draft);
            }}
          >
            <div className={styles.search}>
              <TextField
                id={`${ids}-search`}
                label={glossaryCopy.searchLabel}
                type="search"
                autoComplete="off"
                controlSize="small"
                maxLength={MAX_SEARCH_LENGTH}
                value={draft}
                // Enter applies at once. The form holds a second text input (Owner), so the
                // browser would not submit it implicitly.
                onKeyDown={(event) => {
                  if (event.key !== "Enter") return;
                  event.preventDefault();
                  applySearch(draft);
                }}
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
            <div className={styles.filters}>
              <FilterFields
                idPrefix={`${ids}-toolbar`}
                filters={filtersOf(search)}
                onChange={update}
                readsAll={readsAll}
                picked={picked}
                onPick={setPicked}
                fieldClass={styles.filter}
                ownerClass={cx(styles.filter, styles.owner)}
              />
              {filtered ? (
                <div className={styles.action}>{clearButton}</div>
              ) : null}
            </div>
            <div className={styles.phoneAction}>
              <Button
                variant="secondary"
                size="small"
                icon={SlidersHorizontal}
                onClick={() => {
                  setDrawerFilters(filtersOf(search));
                  setDrawerOpen(true);
                }}
              >
                {glossaryCopy.filters.button(count)}
              </Button>
            </div>
          </form>
        </div>
        <AlphabetFilter search={search} letters={list.firstPage?.letters} />
        <TermTable
          list={list}
          filtered={filtered}
          emptyBody={
            canPropose
              ? glossaryCopy.emptyBodyProposer
              : glossaryCopy.emptyBodyReader
          }
          emptyAction={emptyActions}
          clearFilters={
            <Button variant="secondary" size="small" onClick={clearAll}>
              {glossaryCopy.clearFilters}
            </Button>
          }
        />
      </div>
      <Drawer
        open={drawerOpen}
        onOpenChange={setDrawerOpen}
        title={glossaryCopy.filters.drawerTitle}
        side="end"
      >
        <form
          className={styles.drawerForm}
          onSubmit={(event) => {
            event.preventDefault();
            update(drawerFilters);
            setDrawerOpen(false);
          }}
        >
          <FilterFields
            idPrefix={`${ids}-drawer`}
            filters={drawerFilters}
            onChange={(next) => {
              setDrawerFilters((current) => ({ ...current, ...next }));
            }}
            readsAll={readsAll}
            picked={picked}
            onPick={setPicked}
            fieldClass={undefined}
            ownerClass={undefined}
          />
          <div className={styles.drawerActions}>
            <Button type="submit" variant="primary" size="small">
              {glossaryCopy.filters.showResults}
            </Button>
            <Button
              variant="ghost"
              size="small"
              onClick={() => {
                update(NO_FILTERS);
                setDrawerOpen(false);
              }}
            >
              {glossaryCopy.clearFilters}
            </Button>
          </div>
        </form>
      </Drawer>
    </>
  );
}
