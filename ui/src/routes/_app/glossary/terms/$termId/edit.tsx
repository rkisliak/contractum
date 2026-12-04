import { createFileRoute } from "@tanstack/react-router";
import { boundedId } from "@/features/glossary/search";
import { ChangeTermPage } from "@/features/glossary/TermForm";

export type EditTermSearch = { again?: string | undefined };

// "Propose a change to {name}": the term form pre-filled from the approved version, or with
// `?again=` from a rejected change of the caller's ("Propose again"). It is a page of its own, so
// the term layout renders it without the term header and tabs.
export const Route = createFileRoute("/_app/glossary/terms/$termId/edit")({
  validateSearch: (search: Record<string, unknown>): EditTermSearch => ({
    again: boundedId(search.again),
  }),
  component: function TermEditRoute() {
    const { termId } = Route.useParams();
    const { again } = Route.useSearch();
    return <ChangeTermPage key={termId} termId={termId} again={again} />;
  },
});
