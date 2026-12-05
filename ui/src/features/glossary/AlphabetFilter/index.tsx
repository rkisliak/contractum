// AlphabetFilter: the A-Z strip of /glossary/terms. It is a filter, never in-page anchors (the list
// is keyset-paged, so the whole glossary is never on one page): each letter sets `?letter=` and
// keeps the other filters, "All" clears it, "#" stands for names that start with anything else.
// `letters` is the server's set of first letters among the terms the caller may see under the
// current filters (the letter aside), so a letter with no visible term is a non-interactive,
// non-focusable span instead of a link to an empty page. It reveals nothing the list does not.
// Without the set (loading, failed), every letter is a link. One row that scrolls sideways and
// never wraps; the current letter carries aria-current and is scrolled into view.
import { Link } from "@tanstack/react-router";
import { useEffect, useRef } from "react";
import { cx } from "@/lib/cx";
import { glossaryCopy } from "../copy";
import type { GlossarySearch } from "../search";
import styles from "./AlphabetFilter.module.css";

const LETTERS = [
  ...Array.from({ length: 26 }, (_, index) => String.fromCodePoint(65 + index)),
  "#",
];

export function AlphabetFilter({
  search,
  letters,
}: Readonly<{
  search: GlossarySearch;
  letters: readonly string[] | undefined;
}>) {
  const current = search.letter;
  const listRef = useRef<HTMLUListElement>(null);
  const currentRef = useRef<HTMLAnchorElement>(null);

  // Scroll the strip (only the strip, never the page) so the current letter is in view.
  useEffect(() => {
    const list = listRef.current;
    const item = currentRef.current;
    if (list === null || item === null) return;
    const start = item.offsetLeft - list.offsetLeft;
    const end = start + item.offsetWidth;
    if (start < list.scrollLeft || end > list.scrollLeft + list.clientWidth)
      list.scrollLeft = start - (list.clientWidth - item.offsetWidth) / 2;
  }, [current]);

  const known = letters === undefined ? null : new Set(letters);
  const item = (letter: string | undefined, text: string) => {
    const selected = letter === current;
    const enabled =
      selected || letter === undefined || known === null || known.has(letter);
    return (
      <li key={text} className={styles.item}>
        {enabled ? (
          <Link
            ref={selected ? currentRef : undefined}
            to="/glossary/terms"
            search={{ ...search, letter }}
            replace
            // The router marks the link to the URL on screen `aria-current="page"`: that is the
            // current letter (or All), since every letter is its own URL.
            // "All" sets the letter to undefined: an explicit undefined must match too.
            activeOptions={{ includeSearch: true, explicitUndefined: true }}
            className={cx(styles.letter, selected && styles.current)}
          >
            {text}
          </Link>
        ) : (
          <span
            aria-disabled="true"
            className={cx(styles.letter, styles.disabled)}
          >
            {text}
          </span>
        )}
      </li>
    );
  };

  return (
    <nav aria-label="Filter by first letter" className={styles.nav}>
      <ul ref={listRef} className={styles.list}>
        {item(undefined, glossaryCopy.alphabet.all)}
        {LETTERS.map((letter) => item(letter, letter))}
      </ul>
    </nav>
  );
}
