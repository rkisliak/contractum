import { createFileRoute } from "@tanstack/react-router";
import { ChangeTermPage } from "@/features/glossary/TermForm";

// "Propose a change to {name}": the term form pre-filled from the approved version. It is a page
// of its own, so the term layout renders it without the term header and tabs.
export const Route = createFileRoute("/_app/glossary/terms/$termId/edit")({
  component: function TermEditRoute() {
    const { termId } = Route.useParams();
    return <ChangeTermPage key={termId} termId={termId} />;
  },
});
