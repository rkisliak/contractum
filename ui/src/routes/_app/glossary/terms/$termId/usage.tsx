import { createFileRoute } from "@tanstack/react-router";
import { TermUsage } from "@/features/glossary/TermUsage";

export const Route = createFileRoute("/_app/glossary/terms/$termId/usage")({
  component: function TermUsageRoute() {
    const { termId } = Route.useParams();
    return <TermUsage termId={termId} />;
  },
});
