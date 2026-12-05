// Tabs and TabNav (UI-SPEC 5.10): underline flavour only. `Tabs` switches panels in place (Radix,
// roving tabindex, arrow keys). `TabNav` is a nav of route links, the current one marked
// aria-current="page" by the router. Never mix the two in one list. A TabNav with a single tab
// is not rendered. When the tabs scroll sideways (a phone), the current one is scrolled into
// view, so the page always shows which tab it is.
import * as RadixTabs from "@radix-ui/react-tabs";
import { Link, useRouterState } from "@tanstack/react-router";
import { useLayoutEffect, useRef } from "react";
import type { ReactNode } from "react";
import styles from "./Tabs.module.css";

export type TabItem = { value: string; label: string; content: ReactNode };

export function Tabs({
  label,
  items,
  value,
  defaultValue,
  onValueChange,
}: Readonly<{
  /** Accessible name of the tab list. */
  label: string;
  items: TabItem[];
  value?: string;
  defaultValue?: string;
  onValueChange?: (value: string) => void;
}>) {
  return (
    <RadixTabs.Root
      className={styles.root}
      value={value}
      defaultValue={defaultValue ?? items[0]?.value}
      onValueChange={onValueChange}
    >
      <RadixTabs.List className={styles.list} aria-label={label}>
        {items.map((item) => (
          <RadixTabs.Trigger
            key={item.value}
            value={item.value}
            className={styles.tab}
          >
            {item.label}
          </RadixTabs.Trigger>
        ))}
      </RadixTabs.List>
      {items.map((item) => (
        <RadixTabs.Content
          key={item.value}
          value={item.value}
          className={styles.panel}
        >
          {item.content}
        </RadixTabs.Content>
      ))}
    </RadixTabs.Root>
  );
}

export type TabNavItem = {
  /** A router path, already resolved ("/folders/abc/contracts"). */
  to: string;
  label: string;
  /** Match the path exactly (the index tab), otherwise any child path matches too. */
  exact?: boolean;
};

export function TabNav({
  label,
  items,
}: Readonly<{
  label: string;
  items: TabNavItem[];
}>) {
  const list = useRef<HTMLUListElement>(null);
  const pathname = useRouterState({
    select: (state) => state.location.pathname,
  });
  const count = items.length;
  // Scroll the list (never the page) so the current tab is fully visible.
  useLayoutEffect(() => {
    const box = list.current;
    const current = box?.querySelector<HTMLElement>('[aria-current="page"]');
    if (!box || !current) return;
    const start = current.offsetLeft - box.offsetLeft;
    const end = start + current.offsetWidth;
    if (end > box.scrollLeft + box.clientWidth)
      box.scrollLeft = end - box.clientWidth;
    else if (start < box.scrollLeft) box.scrollLeft = start;
  }, [pathname, count]);
  if (items.length < 2) return null;
  return (
    <nav aria-label={label} className={styles.nav}>
      <ul ref={list} className={styles.list}>
        {items.map((item) => (
          <li key={item.to}>
            <Link
              to={item.to}
              className={styles.tab}
              activeOptions={{
                exact: item.exact ?? false,
                includeSearch: false,
              }}
            >
              {item.label}
            </Link>
          </li>
        ))}
      </ul>
    </nav>
  );
}
