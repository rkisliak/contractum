// "Propose missing term" from the draft editor's Glossary panel (Phase 21 D-05): the Phase 20 term
// form in a dialog, so the author never leaves the draft. The name starts as the panel's search
// text and the scope as the contract's folder when the caller may propose there. On submit the
// dialog closes and hands back the new Proposed term; it never touches the editor buffer. Who may
// propose where only narrows the choice: the API checks glossary:propose again on submit.
import type { Folder, GlossaryTerm } from "@/api/types";
import { Dialog } from "@/components/Dialog";
import { Skeleton } from "@/components/states";
import { useHeldAccess } from "@/features/access/useHeldAccess";
import { useMe } from "@/features/access/useMe";
import { useFolderList } from "@/features/folders/api";
import { glossaryCopy } from "../copy";
import { emptyValues, proposableFolders, TermForm } from "../TermForm";

const copy = glossaryCopy.picker;

/** The folders the caller may propose a term in, or undefined while access loads. */
export function useProposableFolders(): readonly Folder[] | undefined {
  const held = useHeldAccess();
  const folders = useFolderList();
  if (held.data === undefined || folders.data === undefined) return undefined;
  return proposableFolders(folders.data.folders, held.data);
}

function ProposeForm({
  name,
  folderId,
  options,
  onDone,
  onCancel,
}: Readonly<{
  name: string;
  folderId: string | null;
  options: readonly Folder[];
  onDone: (term: GlossaryTerm) => void;
  onCancel: () => void;
}>) {
  const me = useMe();
  if (me.data === undefined)
    return <Skeleton label={glossaryCopy.loadingTerm} rows={6} />;
  const onlyOption = options.length === 1 ? (options[0]?.id ?? "") : "";
  const preselected =
    folderId !== null && options.some((option) => option.id === folderId)
      ? folderId
      : onlyOption;
  const initial = {
    ...emptyValues(preselected, {
      type: "user",
      id: me.data.principal_id,
      label: me.data.display_name,
    }),
    name,
  };
  return (
    <TermForm
      mode={{ kind: "new" }}
      initial={initial}
      folderOptions={options}
      onDone={onDone}
      onCancel={onCancel}
    />
  );
}

export function ProposeTermDialog({
  open,
  onOpenChange,
  name,
  folderId,
  options,
  onProposed,
}: Readonly<{
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** The panel's search text: the new term's starting name. */
  name: string;
  /** The contract's folder. */
  folderId: string | null;
  /** The folders the caller may propose in (useProposableFolders). */
  options: readonly Folder[];
  onProposed: (term: GlossaryTerm) => void;
}>) {
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title={copy.proposeTitle}
      size={1280}
    >
      <ProposeForm
        name={name}
        folderId={folderId}
        options={options}
        onDone={(term) => {
          onOpenChange(false);
          onProposed(term);
        }}
        onCancel={() => {
          onOpenChange(false);
        }}
      />
    </Dialog>
  );
}
