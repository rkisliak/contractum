import { createFileRoute } from "@tanstack/react-router";
import { TermOverviewTab } from "@/features/glossary/TermOverview";

export const Route = createFileRoute("/_app/glossary/terms/$termId/")({
  component: function TermOverviewRoute() {
    const { termId } = Route.useParams();
    return <TermOverviewTab termId={termId} />;
  },
});
