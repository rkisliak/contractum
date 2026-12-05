import { createFileRoute } from "@tanstack/react-router";
import {
  DryRunPage,
  type DryRunSearch,
} from "@/features/governance/DryRunPage";

function versionParam(value: unknown): number | "draft" | undefined {
  if (value === "draft") return "draft";
  const number = Number(value);
  return Number.isInteger(number) && number > 0 ? number : undefined;
}

export const Route = createFileRoute("/_app/governance/dry-run")({
  validateSearch: (search: Record<string, unknown>): DryRunSearch => {
    const version = versionParam(search.version);
    return {
      ...(typeof search.rule_set_id === "string" && search.rule_set_id !== ""
        ? { rule_set_id: search.rule_set_id }
        : {}),
      ...(version !== undefined ? { version } : {}),
      ...(typeof search.folder_id === "string" && search.folder_id !== ""
        ? { folder_id: search.folder_id }
        : {}),
    };
  },
  component: function DryRunRoute() {
    const search = Route.useSearch();
    const navigate = Route.useNavigate();
    return (
      <DryRunPage
        search={search}
        onSearchChange={(next) => {
          void navigate({ search: next, replace: true });
        }}
      />
    );
  },
});
