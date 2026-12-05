// The term page's "More actions" menu (Ellipsis): "Confirm still valid" for an approved term (its
// owner, a member of the owner group, a data steward of its folder or a Global admin), "Copy term
// link" (the stable /api/v1/glossary/terms/<id>/versions/<major> address, once a version is
// released), "Withdraw proposal" when the waiting proposal is the caller's, and "Deprecate term"
// for glossary:deprecate holders on an approved term. Items the caller cannot use are hidden, and
// with none left there is no menu. Withdraw and Deprecate confirm through ConfirmDialog; the API
// decides every action again.
import {
  Archive,
  CalendarCheck,
  Ellipsis,
  Link as LinkIcon,
  Undo2,
} from "lucide-react";
import { useState } from "react";
import type { GlossaryTerm, Me } from "@/api/types";
import { IconButton } from "@/components/Button";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { Menu, type MenuItem } from "@/components/Menu";
import { useToast } from "@/components/Toast";
import { useMe } from "@/features/access/useMe";
import { useDeprecateTerm } from "./api";
import { ConfirmValidDialog } from "./ConfirmValidDialog";
import { glossaryCopy } from "./copy";
import { WithdrawDialog } from "./MyProposalsPage";
import type { TermOwner } from "./owner";
import { shownVersion } from "./TermOverview";

const copy = glossaryCopy.actions;

/** True when the caller is the owner: the user itself or a member of the owner group. */
export function ownsTerm(me: Me | undefined, owner: TermOwner | undefined) {
  if (me === undefined || owner === undefined) return false;
  if (owner.type === "user") return owner.id === me.principal_id;
  return me.groups.some(
    (group) => group.type === owner.type && group.id === owner.id,
  );
}

/** The waiting proposal of a term: a change to it, or the new term itself. */
export function pendingOf(
  term: GlossaryTerm,
): { versionId: string; proposedBy: string } | null {
  if (term.pending_proposal)
    return {
      versionId: term.pending_proposal.version_id,
      proposedBy: term.pending_proposal.proposed_by,
    };
  if (term.state === "proposed" && term.proposal)
    return {
      versionId: term.proposal.id,
      proposedBy: term.proposal.proposed_by,
    };
  return null;
}

type Open = "confirm" | "withdraw" | "deprecate" | null;

export function TermActions({
  term,
  can,
  onCopyFailed,
}: Readonly<{
  term: GlossaryTerm;
  /** The caller's capability in the term's folder. */
  can: (permission: string) => boolean;
  /** The clipboard refused: the page shows the link to copy by hand. */
  onCopyFailed: (url: string) => void;
}>) {
  const me = useMe();
  const toast = useToast();
  const deprecate = useDeprecateTerm(term.id);
  const [open, setOpen] = useState<Open>(null);
  const approved = term.state === "approved";
  const owner = shownVersion(term)?.owner;
  const pending = pendingOf(term);
  const link =
    term.stable_url === null
      ? null
      : new URL(term.stable_url, window.location.origin).toString();

  const items: MenuItem[] = [
    ...(approved && (ownsTerm(me.data, owner) || can("glossary:approve"))
      ? [
          {
            label: glossaryCopy.confirm.action,
            icon: CalendarCheck,
            onSelect: () => {
              setOpen("confirm");
            },
          },
        ]
      : []),
    ...(link === null
      ? []
      : [
          {
            label: copy.copyLink,
            icon: LinkIcon,
            onSelect: () => {
              navigator.clipboard.writeText(link).then(
                () => {
                  toast({ title: copy.linkCopied });
                },
                () => {
                  onCopyFailed(link);
                },
              );
            },
          },
        ]),
    ...(pending !== null &&
    pending.proposedBy === me.data?.principal_id &&
    can("glossary:propose")
      ? [
          {
            label: glossaryCopy.proposals.withdraw,
            icon: Undo2,
            danger: true,
            onSelect: () => {
              setOpen("withdraw");
            },
          },
        ]
      : []),
    ...(approved && can("glossary:deprecate")
      ? [
          {
            label: copy.deprecate,
            icon: Archive,
            danger: true,
            onSelect: () => {
              setOpen("deprecate");
            },
          },
        ]
      : []),
  ];
  if (items.length === 0) return null;

  const close = () => {
    setOpen(null);
  };
  return (
    <>
      <Menu
        trigger={
          <IconButton
            icon={Ellipsis}
            aria-label={copy.more}
            variant="outline-neutral"
            size={36}
          />
        }
        items={items}
      />
      <ConfirmValidDialog
        open={open === "confirm"}
        onOpenChange={(next) => {
          if (!next) close();
        }}
        termId={term.id}
        name={term.name}
      />
      <WithdrawDialog
        target={
          open === "withdraw" && pending !== null
            ? { versionId: pending.versionId, name: term.name }
            : null
        }
        onClose={close}
      />
      <ConfirmDialog
        open={open === "deprecate"}
        onOpenChange={(next) => {
          if (!next) close();
        }}
        title={copy.deprecateTitle(term.name)}
        body={copy.deprecateBody}
        confirmLabel={copy.deprecate}
        dismissLabel={copy.keepTerm}
        busyLabel={copy.deprecating}
        onConfirm={async () => {
          await deprecate.mutateAsync();
          toast({ title: copy.deprecated(term.name) });
        }}
      />
    </>
  );
}
