import { createFileRoute } from "@tanstack/react-router";
import {
  CandidatesPage,
  validateCandidateSearch,
} from "@/features/glossary/CandidatesPage";

// /glossary/candidates: the candidate terms the caller may see. `?state=&q=`: the state (Open when
// absent) and the search text; an absent or invalid value is undefined, so the router drops it.
export const Route = createFileRoute("/_app/glossary/candidates/")({
  validateSearch: validateCandidateSearch,
  component: function CandidatesRoute() {
    const search = Route.useSearch();
    const navigate = Route.useNavigate();
    return (
      <CandidatesPage
        search={search}
        onSearchChange={(next) => {
          void navigate({
            search: { state: next.state, q: next.q || undefined },
            replace: true,
          });
        }}
      />
    );
  },
});
