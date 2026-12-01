import { createFileRoute } from "@tanstack/react-router";
import { NewTermPage } from "@/features/glossary/TermForm";

export type NewTermSearch = { folder: string | undefined };

export const Route = createFileRoute("/_app/glossary/terms/new")({
  // `?folder=`: the scope to preselect, a bounded id (the form offers only folders the caller may
  // propose in). The key is always returned, so a raw value never passes through.
  validateSearch: (search: Record<string, unknown>): NewTermSearch => ({
    folder:
      typeof search.folder === "string" && search.folder !== ""
        ? search.folder.slice(0, 64)
        : undefined,
  }),
  component: function NewTermRoute() {
    const { folder } = Route.useSearch();
    return <NewTermPage folder={folder} />;
  },
});
