import { createFileRoute } from "@tanstack/react-router";
import {
  TermVersions,
  type VersionsSearch,
} from "@/features/glossary/TermVersions";

/** A version id from the URL: a bounded string, else absent. */
function versionId(value: unknown): string | undefined {
  return typeof value === "string" && value !== ""
    ? value.slice(0, 64)
    : undefined;
}

export const Route = createFileRoute("/_app/glossary/terms/$termId/versions")({
  // Every key is returned (undefined when absent), so a raw value never passes through.
  validateSearch: (search: Record<string, unknown>): VersionsSearch => ({
    from: versionId(search.from),
    to: versionId(search.to),
  }),
  component: function TermVersionsRoute() {
    const { termId } = Route.useParams();
    const search = Route.useSearch();
    const navigate = Route.useNavigate();
    return (
      <TermVersions
        termId={termId}
        search={search}
        onSearchChange={(next) => {
          void navigate({ search: next, replace: true });
        }}
      />
    );
  },
});
