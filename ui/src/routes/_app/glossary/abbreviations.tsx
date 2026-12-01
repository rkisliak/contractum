import { createFileRoute } from "@tanstack/react-router";
import {
  AbbreviationsPage,
  validateAbbreviationSearch,
} from "@/features/glossary/AbbreviationsPage";

// /glossary/abbreviations: the built-in and per-Organization abbreviation lists (the
// "Abbreviations" tab). `?org=&q=`: the selected Organization and the search text; an absent or
// invalid value is undefined, so the router drops it.
export const Route = createFileRoute("/_app/glossary/abbreviations")({
  validateSearch: validateAbbreviationSearch,
  component: function AbbreviationsRoute() {
    const search = Route.useSearch();
    const navigate = Route.useNavigate();
    return (
      <AbbreviationsPage
        search={search}
        onSearchChange={(next) => {
          void navigate({
            search: {
              org: next.org || undefined,
              q: next.q || undefined,
            },
            replace: true,
          });
        }}
      />
    );
  },
});
