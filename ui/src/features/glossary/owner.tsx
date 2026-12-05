// A term owner in words: a user by display name (PrincipalName), a group by its kind and short id,
// because identity names users only. The full id is the tooltip.
import {
  PrincipalName,
  shortPrincipal,
  usePrincipalName,
} from "@/components/PrincipalName";
import { principalTypeLabel } from "@/features/admin/principal";

export type TermOwner = { type: string; id: string };

function groupLabel(owner: TermOwner): string {
  return `${principalTypeLabel(owner.type)} ${owner.id.slice(0, 8)}`;
}

/** The owner as text, for sentences such as the header fact row. */
export function useOwnerLabel(owner: TermOwner | null | undefined): string {
  const name = usePrincipalName(owner?.type === "user" ? owner.id : null);
  if (!owner) return "";
  if (owner.type !== "user") return groupLabel(owner);
  return name ?? shortPrincipal(owner.id);
}

export function OwnerName({ owner }: Readonly<{ owner: TermOwner }>) {
  if (owner.type === "user") return <PrincipalName id={owner.id} />;
  return <span title={owner.id}>{groupLabel(owner)}</span>;
}
