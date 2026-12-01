// /glossary/terms: the terms the caller may see, searched by name, synonym, abbreviation or
// meaning. The search box is bound to `?q=` (300 ms debounce, at most 200 characters), so a
// search can be bookmarked and shared. Scope is a column and a filter here, never a folder tab.
import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/Button";
import { TextField } from "@/components/form";
import { PageHeader } from "@/components/PageHeader";
import { holdsAny, useHeldAccess } from "@/features/access/useHeldAccess";
import { glossaryCopy } from "./copy";
import { TermTable } from "./TermTable";
import styles from "@/features/governance/gov.module.css";

export type GlossarySearch = { q?: string };

export const MAX_SEARCH_LENGTH = 200;
const SEARCH_DEBOUNCE_MS = 300;

export function GlossaryPage({
  search,
  onSearchChange,
}: {
  search: GlossarySearch;
  onSearchChange: (next: GlossarySearch) => void;
}) {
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
  function apply(value: string) {
    window.clearTimeout(timer.current);
    const next = value.trim();
    onSearchChange(next ? { q: next } : {});
  }

  const held = useHeldAccess();
  const canPropose =
    held.data !== undefined && holdsAny(held.data, "glossary:propose");

  return (
    <>
      <PageHeader
        title={glossaryCopy.title}
        description={glossaryCopy.description}
        breadcrumbs={[{ label: "Home", to: "/" }]}
      />
      <div className={styles.stack}>
        <form
          role="search"
          className={styles.toolbar}
          onSubmit={(event) => {
            event.preventDefault();
            apply(draft);
          }}
        >
          <div className={styles.toolbarField}>
            <TextField
              id="glossary-search"
              label={glossaryCopy.searchLabel}
              type="search"
              autoComplete="off"
              controlSize="small"
              maxLength={MAX_SEARCH_LENGTH}
              value={draft}
              onChange={(event) => {
                const value = event.target.value;
                setDraft(value);
                window.clearTimeout(timer.current);
                timer.current = window.setTimeout(() => {
                  apply(value);
                }, SEARCH_DEBOUNCE_MS);
              }}
            />
          </div>
        </form>
        <TermTable
          params={q ? { q } : {}}
          filtered={q !== ""}
          emptyBody={
            canPropose
              ? glossaryCopy.emptyBodyProposer
              : glossaryCopy.emptyBodyReader
          }
          clearFilters={
            <Button
              variant="secondary"
              size="small"
              onClick={() => {
                setDraft("");
                apply("");
              }}
            >
              {glossaryCopy.clearFilters}
            </Button>
          }
        />
      </div>
    </>
  );
}
