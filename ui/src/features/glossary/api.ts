// Glossary term reads over the typed client. Every query key starts with "glossary", so one
// invalidation refreshes the list, a term and its versions. The list is a keyset list without a
// total (GET /glossary/terms answers only the terms the caller may see).
import { useQuery } from "@tanstack/react-query";
import { useRouteContext } from "@tanstack/react-router";
import type { paths } from "@/api/schema.gen";
import type {
  GlossaryTerm,
  GlossaryTermList,
  GlossaryTermListItem,
  GlossaryTermVersion,
} from "@/api/types";
import { useCursorList } from "@/lib/useCursorList";

type ListQuery = NonNullable<
  paths["/api/v1/glossary/terms"]["get"]["parameters"]["query"]
>;

/** The list filters the screens send; the hook adds the page size and the cursor. */
export type TermListParams = Omit<ListQuery, "limit" | "cursor">;

export const glossaryKeys = {
  all: ["glossary"] as const,
  list: (params: TermListParams) =>
    ["glossary", "terms", "list", params] as const,
  term: (id: string) => ["glossary", "terms", "detail", id] as const,
  version: (id: string, ref: string) =>
    ["glossary", "terms", "version", id, ref] as const,
};

export const TERM_PAGE_SIZE = 50;

function useApi() {
  return useRouteContext({ from: "__root__" }).api;
}

/**
 * The terms the caller may see, in keyset pages ("Load more terms"). Pass only the filters that
 * are set, so equal views share one query key.
 */
export function useTermList(filters: TermListParams) {
  const api = useApi();
  return useCursorList<GlossaryTermListItem, GlossaryTermList>({
    queryKey: glossaryKeys.list(filters),
    fetchPage: async (cursor) => {
      const { data } = await api.GET("/api/v1/glossary/terms", {
        params: {
          query: {
            ...filters,
            limit: TERM_PAGE_SIZE,
            ...(cursor === null ? {} : { cursor }),
          },
        },
      });
      if (data === undefined)
        throw new Error("GET /glossary/terms had no body");
      return data;
    },
  });
}

/** One term; a hidden or unknown term is a 404 (render NotFound). */
export function useTerm(id: string) {
  const api = useApi();
  return useQuery({
    queryKey: glossaryKeys.term(id),
    queryFn: async (): Promise<GlossaryTerm> => {
      const { data } = await api.GET("/api/v1/glossary/terms/{term_id}", {
        params: { path: { term_id: id } },
      });
      if (data === undefined)
        throw new Error("GET /glossary/terms/{id} had no body");
      return data;
    },
  });
}

/** One version of a term by its reference: a major ("2") or an exact version ("2.1"). */
export function useTermVersion(id: string, ref: string | null) {
  const api = useApi();
  return useQuery({
    queryKey: glossaryKeys.version(id, ref ?? ""),
    enabled: ref !== null,
    queryFn: async (): Promise<GlossaryTermVersion> => {
      const { data } = await api.GET(
        "/api/v1/glossary/terms/{term_id}/versions/{ref}",
        { params: { path: { term_id: id, ref: ref ?? "" } } },
      );
      if (data === undefined)
        throw new Error("GET /glossary/terms/{id}/versions/{ref} had no body");
      return data;
    },
  });
}
