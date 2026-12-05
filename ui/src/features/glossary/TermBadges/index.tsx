// TermBadges: a term's state, version, classification, PII and overdue badges, always in that
// order, each with its text and an aria-hidden icon (the shared `statusBadges` rows). Pass only
// the facts a place shows: the list's State column passes the state and the overdue flag, its
// Classification column the classification and PII. An absent fact renders nothing: there is no
// "No PII" badge and no "Not overdue" badge.
import { CircleHelp, Tag } from "lucide-react";
import { Badge } from "@/components/Badge";
import {
  StatusBadge,
  statusBadges,
  type StatusBadgeKey,
} from "@/components/Badge/status";
import { classificationLabel, glossaryCopy, termStateLabel } from "../copy";
import styles from "./TermBadges.module.css";

function known(key: string): key is StatusBadgeKey {
  return key in statusBadges;
}

function StateBadge({ state }: Readonly<{ state: string }>) {
  const key = `term-${state}`;
  if (known(key)) return <StatusBadge status={key} />;
  return (
    <Badge intent="neutral" icon={CircleHelp}>
      {termStateLabel(state)}
    </Badge>
  );
}

function ClassificationBadge({
  classification,
}: Readonly<{ classification: string }>) {
  const key = `classification-${classification}`;
  if (known(key)) return <StatusBadge status={key} />;
  return (
    <Badge intent="neutral" icon={CircleHelp}>
      {classificationLabel(classification)}
    </Badge>
  );
}

export function TermBadges({
  state,
  version,
  classification,
  pii = false,
  overdue = false,
}: Readonly<{
  state?: string;
  /** "2.1": shown as "Version 2.1" in the normal font. */
  version?: string;
  classification?: string;
  pii?: boolean;
  overdue?: boolean;
}>) {
  return (
    <span className={styles.badges}>
      {state === undefined ? null : <StateBadge state={state} />}
      {version === undefined ? null : (
        <Badge intent="neutral" icon={Tag}>
          {glossaryCopy.version(version)}
        </Badge>
      )}
      {classification === undefined ? null : (
        <ClassificationBadge classification={classification} />
      )}
      {pii ? <StatusBadge status="pii" /> : null}
      {overdue ? <StatusBadge status="review-overdue" /> : null}
    </span>
  );
}
