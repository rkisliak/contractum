// Shared StatusBadge intent map (UI-SPEC 5.7). Later phases add rows here (lifecycle, kind,
// mandatory and enforced labels), never new styling. Icons come with the row so a screen cannot
// pair the wrong glyph with a status. This file stays `.ts` (the plan's path), so the component
// is built with createElement rather than JSX.
import type { LucideIcon } from "lucide-react";
import {
  Archive,
  Building2,
  CalendarClock,
  CircleCheck,
  CircleDot,
  CircleX,
  FingerprintPattern,
  Globe,
  History,
  Lock,
  Minus,
  Pencil,
  Plus,
  ShieldMinus,
  ShieldX,
  Sparkles,
  Undo2,
  User,
  UserCheck,
  Zap,
} from "lucide-react";
import { createElement, type ComponentProps, type ReactElement } from "react";
import { Badge, type BadgeIntent } from "./index";

export type StatusBadgeSpec = {
  intent: BadgeIntent;
  icon: LucideIcon;
  label: string;
};

export const statusBadges = {
  local: { intent: "neutral", icon: User, label: "Local account" },
  entra: { intent: "brand", icon: Building2, label: "Microsoft Entra" },
  // Where a principal record comes from, in the admin lists and detail headers (quick 261119-l30).
  "source-local": { intent: "neutral", icon: User, label: "Local" },
  "source-entra": { intent: "brand", icon: Building2, label: "Entra" },
  // Glossary term states, classifications and flags (TermBadges). The label carries the meaning;
  // the colour and icon only repeat it, so the four classification levels read without colour.
  "term-approved": { intent: "success", icon: CircleCheck, label: "Approved" },
  "term-proposed": { intent: "brand", icon: CircleDot, label: "Proposed" },
  "term-deprecated": { intent: "neutral", icon: Archive, label: "Deprecated" },
  "term-rejected": { intent: "danger", icon: CircleX, label: "Rejected" },
  "term-withdrawn": { intent: "neutral", icon: Undo2, label: "Withdrawn" },
  "classification-public": { intent: "neutral", icon: Globe, label: "Public" },
  "classification-internal": {
    intent: "brand",
    icon: Building2,
    label: "Internal",
  },
  "classification-confidential": {
    intent: "warning",
    icon: Lock,
    label: "Confidential",
  },
  "classification-restricted": {
    intent: "danger",
    icon: ShieldX,
    label: "Restricted",
  },
  pii: { intent: "warning", icon: FingerprintPattern, label: "PII" },
  "review-overdue": {
    intent: "warning",
    icon: CalendarClock,
    label: "Review overdue",
  },
  // A term version that a newer approved minor or major replaced (Versions tab).
  "term-superseded": { intent: "neutral", icon: History, label: "Superseded" },
  // How a version changed the term, and the flags a decision carries (Versions, History).
  "change-breaking": { intent: "warning", icon: Zap, label: "Breaking change" },
  "change-minor": { intent: "neutral", icon: Pencil, label: "Minor change" },
  "change-new": { intent: "neutral", icon: Sparkles, label: "New term" },
  "self-approved": {
    intent: "warning",
    icon: UserCheck,
    label: "Self-approved",
  },
  // A Global admin's own proposal in the review queue (only a Global admin approves their own).
  "your-proposal": {
    intent: "warning",
    icon: UserCheck,
    label: "Your proposal",
  },
  "classification-lowered": {
    intent: "warning",
    icon: ShieldMinus,
    label: "Classification lowered",
  },
  // A list value between two versions (TermDiff): the word carries the meaning, not the colour.
  "diff-added": { intent: "success", icon: Plus, label: "Added" },
  "diff-removed": { intent: "danger", icon: Minus, label: "Removed" },
} as const satisfies Record<string, StatusBadgeSpec>;

export type StatusBadgeKey = keyof typeof statusBadges;

export function StatusBadge({
  status,
}: {
  status: StatusBadgeKey;
}): ReactElement {
  const spec: StatusBadgeSpec = statusBadges[status];
  return createElement(
    Badge,
    // The label is the children argument below, which the props type cannot see.
    { intent: spec.intent, icon: spec.icon } as ComponentProps<typeof Badge>,
    spec.label,
  );
}
