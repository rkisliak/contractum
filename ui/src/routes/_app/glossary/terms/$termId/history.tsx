import { createFileRoute } from "@tanstack/react-router";
import { TermHistory } from "@/features/glossary/TermHistory";

export const Route = createFileRoute("/_app/glossary/terms/$termId/history")({
  component: function TermHistoryRoute() {
    const { termId } = Route.useParams();
    return <TermHistory termId={termId} />;
  },
});
