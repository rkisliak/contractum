import { createFileRoute } from "@tanstack/react-router";
import { useFolder } from "@/features/folders/api";
import { GlossaryPolicyPanel } from "@/features/glossary/policy/GlossaryPolicyPanel";

export const Route = createFileRoute("/_app/folders/$folderId/glossary")({
  component: function FolderGlossaryRoute() {
    const { folderId } = Route.useParams();
    const folder = useFolder(folderId);
    return folder.data ? <GlossaryPolicyPanel folder={folder.data} /> : null;
  },
});
