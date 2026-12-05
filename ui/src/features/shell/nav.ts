// The navigation registry (UI-SPEC section 6, D-UI-08-22). Every sidebar entry lives here: a
// section, a route, a lucide icon, a label and an optional `visible` predicate over `/me`. Later
// builders add or edit entries here; they never hand-write sidebar markup. A predicate only hides
// an entry (the API still checks every request), so keep predicates lenient.
import type { LucideIcon } from "lucide-react";
import {
  Activity,
  BookOpenText,
  FileText,
  FlaskConical,
  FolderTree,
  Home,
  Inbox,
  KeyRound,
  LayoutTemplate,
  ListChecks,
  Bell,
  ScrollText,
  Settings,
  Sparkles,
  UserCog,
  Users,
  UsersRound,
} from "lucide-react";
import {
  grantedGlobalPermissions,
  holdsAny,
  type HeldAccess,
} from "@/features/access/useHeldAccess";
import { useReviewQueueSummary } from "@/features/glossary/api";
import { glossaryCopy } from "@/features/glossary/copy";

export type NavEntry = {
  id: string;
  label: string;
  /** A router path. The entry is current when the location starts with it ("/" only exactly). */
  to: string;
  icon: LucideIcon;
  /**
   * Hides the entry when false. Omitted: always shown to a signed-in user. Reads what the caller
   * holds anywhere (ROOT plus every folder with a grant); baseline permissions that every
   * principal holds (`audit:list`, `group:list`, ...) never count, so an entry is shown only when
   * the caller can actually use the area.
   */
  visible?: (access: HeldAccess) => boolean;
  /**
   * Other routes this entry is current on, beside its own (the Glossary list tabs share one
   * entry). Each is matched like `to`: the path itself or anything below it.
   */
  activeFor?: string[];
  /**
   * A React hook that returns how many items wait behind the entry (undefined while unknown). The
   * sidebar shows it as a count pill (not at 0, "99+" above 99) and in the link's name; the rail
   * marks the entry's section with a dot. Called only while the entry is visible.
   */
  useCount?: () => number | undefined;
  /**
   * The word after the count in the link's name: "waiting" names the link "Review queue, 3
   * waiting" (the visible label and pill, plus hidden words, so the name contains what is shown).
   */
  countUnit?: string;
};

export type NavSection = {
  id: string;
  /** Section label (not a heading); omitted for the first, unlabelled group. */
  label?: string;
  entries: NavEntry[];
};

const anyOf =
  (...permissions: string[]) =>
  (access: HeldAccess) =>
    holdsAny(access, ...permissions);

/** True when the caller holds any folder role or any ROOT-granted permission. */
const hasAnyAccess = ({ me }: HeldAccess) =>
  me.assignments.length > 0 || grantedGlobalPermissions(me).length > 0;

export const NAV_SECTIONS: NavSection[] = [
  {
    id: "main",
    label: "Overview",
    entries: [{ id: "home", label: "Home", to: "/", icon: Home }],
  },
  {
    id: "explorer",
    label: "Explorer",
    entries: [
      { id: "folders", label: "Folders", to: "/folders", icon: FolderTree },
      {
        id: "contracts",
        label: "Contracts",
        to: "/contracts",
        icon: FileText,
        visible: anyOf(
          "contract:view",
          "contract:read",
          "contract:read-published",
          "contract:read-metadata",
        ),
      },
      {
        id: "templates",
        label: "Templates",
        to: "/templates",
        icon: LayoutTemplate,
        visible: anyOf("template:read", "template:read-published"),
      },
    ],
  },
  {
    id: "glossary",
    label: "Glossary",
    entries: [
      {
        id: "glossary-terms",
        label: "Terms",
        to: "/glossary/terms",
        icon: BookOpenText,
        // glossary:list is a baseline permission every principal holds; reading a term needs a
        // folder grant, and every folder reader holds glossary:read-approved.
        visible: anyOf("glossary:read-approved", "glossary:read"),
        activeFor: [
          "/glossary/proposals",
          "/glossary/overdue",
          "/glossary/abbreviations",
        ],
      },
      {
        id: "glossary-review",
        label: "Review queue",
        to: "/glossary/review",
        icon: Inbox,
        // Shown wherever the caller may approve terms; the count is the server's, capped at 100.
        visible: anyOf("glossary:approve"),
        useCount: () => useReviewQueueSummary().data,
        countUnit: glossaryCopy.review.navUnit,
      },
      {
        id: "glossary-candidates",
        label: glossaryCopy.candidates.navLabel,
        to: "/glossary/candidates",
        icon: Sparkles,
        // Stewards who curate the glossary somewhere; the API trims every candidate to the
        // evidence the caller may read. The detail pages sit below `to`, so no activeFor.
        visible: anyOf("glossary:curate"),
      },
    ],
  },
  {
    id: "governance",
    label: "Governance",
    entries: [
      {
        id: "rule-sets",
        label: "Rule sets",
        to: "/rule-sets",
        icon: ListChecks,
        visible: anyOf("ruleset:read", "ruleset:read-published"),
      },
      {
        id: "dry-run",
        label: "Dry runs",
        to: "/governance/dry-run",
        icon: FlaskConical,
        visible: anyOf("ruleset:dry-run"),
      },
      {
        id: "drift",
        label: "Drift",
        to: "/governance/drift",
        icon: Activity,
        visible: anyOf("governance:drift-read"),
      },
    ],
  },
  {
    id: "subscriptions",
    label: "Subscriptions",
    entries: [
      {
        id: "cards",
        label: "Subscriptions",
        to: "/cards",
        icon: Bell,
        visible: hasAnyAccess,
      },
    ],
  },
  {
    id: "audit",
    label: "Audit",
    entries: [
      {
        id: "audit",
        label: "Audit log",
        to: "/audit",
        icon: ScrollText,
        visible: anyOf("audit:query", "audit:read"),
      },
    ],
  },
  {
    id: "admin",
    label: "Admin",
    entries: [
      {
        id: "users",
        label: "Users",
        to: "/admin/users",
        icon: Users,
        visible: anyOf("user:read", "user:create"),
      },
      {
        id: "groups",
        label: "Groups",
        to: "/admin/groups",
        icon: UsersRound,
        visible: anyOf(
          "group:read",
          "group:create",
          "group:manage",
          "entra:read",
          "entra:manage",
        ),
      },
      {
        id: "service-accounts",
        label: "Service accounts",
        to: "/admin/service-accounts",
        icon: UserCog,
        visible: anyOf(
          "service-account:read",
          "service-account:create",
          "service-account:manage",
          "entra:read",
          "entra:manage",
        ),
      },
      {
        id: "pats",
        label: "Access tokens",
        to: "/admin/pats",
        icon: KeyRound,
        visible: anyOf("pat:read-all", "pat:revoke-any"),
      },
      {
        id: "settings",
        label: "Settings",
        to: "/admin/settings",
        icon: Settings,
        visible: anyOf("settings:read"),
      },
    ],
  },
];

/** The sections and entries this principal sees; empty sections are dropped. */
export function visibleSections(
  access: HeldAccess | undefined,
  sections: NavSection[] = NAV_SECTIONS,
): NavSection[] {
  return sections
    .map((section) => ({
      ...section,
      entries: section.entries.filter(
        (entry) =>
          entry.visible === undefined ||
          (access !== undefined && entry.visible(access)),
      ),
    }))
    .filter((section) => section.entries.length > 0);
}

/** Whether `pathname` is inside the entry's route or one of its `activeFor` routes. */
export function isCurrent(
  entry: Pick<NavEntry, "to" | "activeFor">,
  pathname: string,
): boolean {
  if (entry.to === "/") return pathname === "/";
  return [entry.to, ...(entry.activeFor ?? [])].some(
    (route) => pathname === route || pathname.startsWith(`${route}/`),
  );
}

/** The entry's name with a count: "Review queue, 3 waiting". */
export function countedName(
  entry: Pick<NavEntry, "label" | "countUnit">,
  count: string,
): string {
  const unit = entry.countUnit ? ` ${entry.countUnit}` : "";
  return `${entry.label}, ${count}${unit}`;
}

/** The count as the pill shows it: nothing at 0 or while unknown, "99+" above 99. */
export function countLabel(count: number | undefined): string | null {
  if (count === undefined || count <= 0) return null;
  return count > 99 ? "99+" : String(count);
}
