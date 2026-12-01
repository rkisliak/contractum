import { createFileRoute, Outlet } from "@tanstack/react-router";
import { TermPage } from "@/features/glossary/TermPage";

// The term page layout: header, notices and tab navigation around the child routes (index =
// Overview, versions, history).
export const Route = createFileRoute("/_app/glossary/terms/$termId")({
  component: function TermRoute() {
    const { termId } = Route.useParams();
    return (
      <TermPage key={termId} termId={termId}>
        <Outlet />
      </TermPage>
    );
  },
});
