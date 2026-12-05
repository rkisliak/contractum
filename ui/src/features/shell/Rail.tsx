// The icon rail (Enterprise preview): a narrow slate column with one icon per navigation section;
// the section holding the current page is a brand tile. Each item has an aria-label and a tooltip.
// A section holding an entry with a count above 0 (the Review queue) carries a 12px dot, and its
// tooltip and name add the count ("Glossary. Review queue, 3 waiting").
// At the bottom: "Versions" (the build of each component), the account menu (avatar; the menu opens to the right), the API docs link and the
// toggle that hides or shows the navigation panel.
import { Link, useRouterState } from "@tanstack/react-router";
import { BookOpen, Info, PanelLeftClose, PanelLeftOpen } from "lucide-react";
import { Tooltip } from "@/components/Tooltip";
import { useHeldAccess } from "@/features/access/useHeldAccess";
import { cx } from "@/lib/cx";
import { AccountMenu } from "./AccountMenu";
import {
  countedName,
  countLabel,
  isCurrent,
  visibleSections,
  type NavEntry,
} from "./nav";
import styles from "./Rail.module.css";

export function Rail({
  panelOpen,
  onTogglePanel,
  onSignOutFailed,
  onShowVersions,
}: Readonly<{
  panelOpen: boolean;
  onTogglePanel: () => void;
  onSignOutFailed: () => void;
  onShowVersions: () => void;
}>) {
  const access = useHeldAccess();
  const pathname = useRouterState({
    select: (state) => state.location.pathname,
  });
  const sections = visibleSections(access.data);
  return (
    <nav aria-label="Sections" className={styles.rail}>
      <ul className={styles.list}>
        {sections.map((section) => {
          const first = section.entries[0];
          if (first === undefined) return null;
          // The single-entry Overview section is named by its page ("Home"), so the rail never
          // shares a name with page tabs such as a contract's "Overview".
          const label =
            section.entries.length === 1 && section.id === "main"
              ? first.label
              : (section.label ?? first.label);
          const current = section.entries.some((entry) =>
            isCurrent(entry, pathname),
          );
          const counted = section.entries.find(
            (entry) => entry.useCount !== undefined,
          );
          const props = { first, label, current };
          return (
            <li key={section.id}>
              {counted?.useCount ? (
                <CountedRailItem
                  {...props}
                  entry={counted}
                  useCount={counted.useCount}
                />
              ) : (
                <RailItem {...props} />
              )}
            </li>
          );
        })}
      </ul>
      <div className={styles.bottom}>
        <Tooltip content="Versions">
          <button
            type="button"
            className={styles.item}
            aria-label="Versions"
            aria-haspopup="dialog"
            onClick={onShowVersions}
          >
            <Info size={20} strokeWidth={1.75} aria-hidden="true" />
          </button>
        </Tooltip>
        <AccountMenu
          variant="rail"
          onSignOutFailed={onSignOutFailed}
          onShowVersions={onShowVersions}
        />
        <Tooltip content="API docs">
          <a
            href="/api/v1/docs"
            target="_blank"
            rel="noopener noreferrer"
            aria-label="API docs (opens in a new tab)"
            className={styles.item}
          >
            <BookOpen size={20} strokeWidth={1.75} aria-hidden="true" />
          </a>
        </Tooltip>
        <Tooltip
          content={
            panelOpen ? "Hide navigation panel" : "Show navigation panel"
          }
        >
          <button
            type="button"
            className={styles.item}
            aria-label={panelOpen ? "Collapse navigation" : "Expand navigation"}
            aria-expanded={panelOpen}
            aria-controls="primary-panel"
            onClick={onTogglePanel}
          >
            {panelOpen ? (
              <PanelLeftClose size={20} strokeWidth={1.75} aria-hidden="true" />
            ) : (
              <PanelLeftOpen size={20} strokeWidth={1.75} aria-hidden="true" />
            )}
          </button>
        </Tooltip>
      </div>
    </nav>
  );
}

type RailItemProps = {
  first: NavEntry;
  label: string;
  current: boolean;
  /** The count sentence ("Review queue, 3 waiting"), or null for no dot. */
  waiting?: string | null;
};

/** A section whose entry has a count hook (one instance per section, so one hook order). */
function CountedRailItem({
  entry,
  useCount,
  ...props
}: Omit<RailItemProps, "waiting"> & {
  entry: NavEntry;
  useCount: () => number | undefined;
}) {
  const count = countLabel(useCount());
  const waiting = count === null ? null : countedName(entry, count);
  return <RailItem {...props} waiting={waiting} />;
}

function RailItem({
  first,
  label,
  current,
  waiting = null,
}: Readonly<RailItemProps>) {
  const Icon = first.icon;
  const name = waiting === null ? label : `${label}. ${waiting}`;
  return (
    <Tooltip content={name}>
      <Link
        to={first.to}
        aria-label={name}
        aria-current={current ? "true" : undefined}
        className={cx(styles.item, current && styles.current)}
      >
        <Icon size={20} strokeWidth={1.75} aria-hidden="true" />
        {waiting === null ? null : (
          <span className={styles.dot} aria-hidden="true" />
        )}
      </Link>
    </Tooltip>
  );
}
