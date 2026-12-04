import { createFileRoute, Outlet, useMatchRoute } from "@tanstack/react-router";
import { TermPage } from "@/features/glossary/TermPage";

// The term page layout: header, notices and tab navigation around the child routes (index =
// Overview, versions, history). The edit child is the full-page term form with its own header, so
// it renders alone.
export const Route = createFileRoute("/_app/glossary/terms/$termId")({
  component: function TermRoute() {
    const { termId } = Route.useParams();
    const matchRoute = useMatchRoute();
    if (matchRoute({ to: "/glossary/terms/$termId/edit", params: { termId } }))
      return <Outlet />;
    return (
      <TermPage key={termId} termId={termId}>
        <Outlet />
      </TermPage>
    );
  },
});
