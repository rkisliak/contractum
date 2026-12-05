// "Promote {label} to a proposed term" (Dialog 1280): the term form in "promote" mode, prefilled
// from the meaning a steward fixed on the candidate (or its label and inferred type), with the
// near-duplicate hint under Name. The folder choice holds only folders of the candidate's
// Organization (its partition folder and below) where the caller curates the glossary. The dialog
// says that the term still needs approval. On 201 the steward lands on the new term's page, which
// shows it as Proposed; 409 term-name-taken is the Name field's error, and 422
// candidate-target-refused and 409 folder-archived render through ProblemAlert while the candidate
// stays open. The folder list only narrows the choice; the API checks it again.
import type { Folder, GlossaryCandidate } from "@/api/types";
import { Dialog } from "@/components/Dialog";
import { Skeleton } from "@/components/states";
import { useHeldAccess } from "@/features/access/useHeldAccess";
import { useMe } from "@/features/access/useMe";
import { useFolderList } from "@/features/folders/api";
import { glossaryCopy, LOGICAL_TYPES } from "./copy";
import { CURATE } from "./ImportDialog";
import { emptyValues, foldersHolding, LIMITS, TermForm } from "./TermForm";

const copy = glossaryCopy.candidateActions;

/** `folder` is `ancestorId` or below it (the parent chain reaches it). */
function isWithin(
  folder: Folder,
  ancestorId: string,
  byId: ReadonlyMap<string, Folder>,
): boolean {
  for (
    let current: Folder | undefined = folder;
    current !== undefined;
    current =
      current.parent_id === null ? undefined : byId.get(current.parent_id)
  )
    if (current.id === ancestorId) return true;
  return false;
}

/**
 * The folders a candidate may be promoted into: its partition folder and the folders below it
 * where the caller curates the glossary.
 */
export function promotionFolders(
  folders: readonly Folder[],
  curatable: readonly Folder[],
  partitionFolderId: string,
): Folder[] {
  const byId = new Map(folders.map((folder) => [folder.id, folder]));
  return curatable.filter((folder) =>
    isWithin(folder, partitionFolderId, byId),
  );
}

/**
 * The term form's starting values: the fixed meaning first, then the label and inferred type. A
 * column name may be longer than a term name, so the suggested name is cut to the term limit.
 */
export function promotionPrefill(detail: GlossaryCandidate): {
  name: string;
  meaning: string;
  logicalType: string;
} {
  const type =
    LOGICAL_TYPES.find((value) => value === detail.meaning?.logical_type) ??
    LOGICAL_TYPES.find((value) => value === detail.logical_type) ??
    "";
  return {
    name: Array.from(detail.meaning?.name ?? detail.label)
      .slice(0, LIMITS.name)
      .join(""),
    meaning: detail.meaning?.definition ?? "",
    logicalType: type,
  };
}

function PromoteForm({
  detail,
  onCancel,
}: Readonly<{
  detail: GlossaryCandidate;
  onCancel: () => void;
}>) {
  const me = useMe();
  const held = useHeldAccess();
  const folders = useFolderList();
  if (
    me.data === undefined ||
    held.data === undefined ||
    folders.data === undefined
  )
    return <Skeleton label={copy.promote} rows={6} />;
  const options = promotionFolders(
    folders.data.folders,
    foldersHolding(folders.data.folders, held.data, CURATE),
    detail.partition_folder_id,
  );
  const onlyOption = options.length === 1 ? (options[0]?.id ?? "") : "";
  const preselected = options.some(
    (folder) => folder.id === detail.partition_folder_id,
  )
    ? detail.partition_folder_id
    : onlyOption;
  const initial = {
    ...emptyValues(preselected, {
      type: "user",
      id: me.data.principal_id,
      label: me.data.display_name,
    }),
    ...promotionPrefill(detail),
  };
  return (
    <TermForm
      mode={{ kind: "promote", candidateId: detail.id }}
      initial={initial}
      folderOptions={options}
      onCancel={onCancel}
    />
  );
}

export function PromoteCandidateDialog({
  open,
  onOpenChange,
  detail,
}: Readonly<{
  open: boolean;
  onOpenChange: (open: boolean) => void;
  detail: GlossaryCandidate;
}>) {
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title={copy.promoteTitle(detail.label)}
      description={copy.promoteIntro}
      size={1280}
    >
      <PromoteForm
        detail={detail}
        onCancel={() => {
          onOpenChange(false);
        }}
      />
    </Dialog>
  );
}
