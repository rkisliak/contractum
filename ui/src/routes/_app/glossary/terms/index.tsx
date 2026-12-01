import { createFileRoute } from "@tanstack/react-router";
import {
  GlossaryPage,
  MAX_SEARCH_LENGTH,
  type GlossarySearch,
} from "@/features/glossary/GlossaryPage";

export const Route = createFileRoute("/_app/glossary/terms/")({
  // `?q=` is the search text, trimmed and cut to the API's limit. A blank one is set to undefined
  // rather than left out: the router keeps raw keys a validator does not return.
  validateSearch: (search: Record<string, unknown>): GlossarySearch => {
    const q =
      typeof search.q === "string"
        ? search.q.trim().slice(0, MAX_SEARCH_LENGTH)
        : "";
    return { q: q || undefined };
  },
  component: function GlossaryRoute() {
    const search = Route.useSearch();
    const navigate = Route.useNavigate();
    return (
      <GlossaryPage
        search={search}
        onSearchChange={(next) => {
          void navigate({ search: next, replace: true });
        }}
      />
    );
  },
});
