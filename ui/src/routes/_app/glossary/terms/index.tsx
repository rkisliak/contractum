import { createFileRoute } from "@tanstack/react-router";
import { GlossaryPage } from "@/features/glossary/GlossaryPage";
import {
  cleanSearch,
  validateGlossarySearch,
} from "@/features/glossary/search";

export const Route = createFileRoute("/_app/glossary/terms/")({
  // `?q=&letter=&state=&classification=&pii=&folder=&owner=`: the search text (trimmed and cut to
  // the API's limit) and the filters. An absent or invalid value is set to undefined rather than
  // left out: the router keeps raw keys a validator does not return.
  validateSearch: validateGlossarySearch,
  component: function GlossaryRoute() {
    const search = Route.useSearch();
    const navigate = Route.useNavigate();
    return (
      <GlossaryPage
        search={search}
        onSearchChange={(next) => {
          void navigate({ search: cleanSearch(next), replace: true });
        }}
      />
    );
  },
});
