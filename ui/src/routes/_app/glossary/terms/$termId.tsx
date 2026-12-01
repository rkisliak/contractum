import { createFileRoute } from "@tanstack/react-router";
import { TermPage } from "@/features/glossary/TermPage";

export const Route = createFileRoute("/_app/glossary/terms/$termId")({
  component: function TermRoute() {
    const { termId } = Route.useParams();
    return <TermPage key={termId} termId={termId} />;
  },
});
