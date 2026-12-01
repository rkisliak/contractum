import { createFileRoute } from "@tanstack/react-router";
import { boundedId } from "@/features/glossary/search";
import { NewTermPage } from "@/features/glossary/TermForm";

export type NewTermSearch = {
  folder: string | undefined;
  /** Optional, so a link that pre-fills nothing need not name it. */
  again?: string | undefined;
};

export const Route = createFileRoute("/_app/glossary/terms/new")({
  // `?folder=`: the scope to preselect (the form offers only folders the caller may propose in).
  // `?again=`: a rejected proposal of the caller's whose values pre-fill the form ("Propose again").
  validateSearch: (search: Record<string, unknown>): NewTermSearch => ({
    folder: boundedId(search.folder),
    again: boundedId(search.again),
  }),
  component: function NewTermRoute() {
    const { folder, again } = Route.useSearch();
    return <NewTermPage folder={folder} again={again} />;
  },
});
