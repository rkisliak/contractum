// Glossary term reads over the typed client. Every query key starts with "glossary", so one
// invalidation refreshes the list, a term and its versions. The list is a keyset list without a
// total (GET /glossary/terms answers only the terms the caller may see).
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouteContext } from "@tanstack/react-router";
import type { paths } from "@/api/schema.gen";
import type {
  GlossaryChangeCheck,
  GlossarySimilarItem,
  GlossaryTerm,
  GlossaryTermHistory,
  GlossaryTermHistoryItem,
  GlossaryTermList,
  GlossaryTermListItem,
  GlossaryTermProposal,
  GlossaryTermVersion,
  GlossaryTermVersionList,
  GlossaryTermVersionListItem,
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
  versions: (id: string) => ["glossary", "terms", "versions", id] as const,
  history: (id: string) => ["glossary", "terms", "history", id] as const,
  similar: (name: string, folderId: string, excludeTermId: string | null) =>
    ["glossary", "similar", { name, folderId, excludeTermId }] as const,
  changeCheck: (id: string, body: GlossaryTermProposal | null) =>
    ["glossary", "terms", "change-check", id, body] as const,
  relatedOptions: (q: string) => ["glossary", "related-options", q] as const,
};

export const TERM_PAGE_SIZE = 50;
/** A term has few versions: one page of the API's maximum holds them all in practice. */
export const VERSION_PAGE_SIZE = 100;
export const HISTORY_PAGE_SIZE = 50;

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

/**
 * A term's versions, newest first, in keyset pages. Readers get the released versions; callers who
 * read proposals in the term's folder also get the proposed, rejected and withdrawn ones.
 */
export function useTermVersions(id: string) {
  const api = useApi();
  return useCursorList<GlossaryTermVersionListItem, GlossaryTermVersionList>({
    queryKey: glossaryKeys.versions(id),
    fetchPage: async (cursor) => {
      const { data } = await api.GET(
        "/api/v1/glossary/terms/{term_id}/versions",
        {
          params: {
            path: { term_id: id },
            query: {
              limit: VERSION_PAGE_SIZE,
              ...(cursor === null ? {} : { cursor }),
            },
          },
        },
      );
      if (data === undefined)
        throw new Error("GET /glossary/terms/{id}/versions had no body");
      return data;
    },
  });
}

/**
 * Who changed a term and when, newest first, from the allow-listed history. Only holders of
 * glossary:read in the term's folder are answered: pass `enabled` false for anyone else.
 */
export function useTermHistory(id: string, enabled: boolean) {
  const api = useApi();
  return useCursorList<GlossaryTermHistoryItem, GlossaryTermHistory>({
    queryKey: glossaryKeys.history(id),
    enabled,
    fetchPage: async (cursor) => {
      const { data } = await api.GET(
        "/api/v1/glossary/terms/{term_id}/history",
        {
          params: {
            path: { term_id: id },
            query: {
              limit: HISTORY_PAGE_SIZE,
              ...(cursor === null ? {} : { cursor }),
            },
          },
        },
      );
      if (data === undefined)
        throw new Error("GET /glossary/terms/{id}/history had no body");
      return data;
    },
  });
}

/** A name shorter than this asks nothing: the server answers an empty list below 3 characters. */
export const SIMILAR_MIN_CHARS = 3;
/** The related-terms search asks the list from this many characters on. */
export const RELATED_MIN_CHARS = 2;
export const RELATED_PAGE_SIZE = 20;

/**
 * Up to five terms the caller may see in the folder chain whose name or a synonym equals or
 * resembles `name`. Asked only with a folder and at least three characters; `excludeTermId` leaves
 * out the term being changed.
 */
export function useSimilarTerms(
  name: string,
  folderId: string,
  excludeTermId: string | null = null,
) {
  const api = useApi();
  const trimmed = name.trim();
  return useQuery({
    queryKey: glossaryKeys.similar(trimmed, folderId, excludeTermId),
    enabled: folderId !== "" && trimmed.length >= SIMILAR_MIN_CHARS,
    queryFn: async (): Promise<GlossarySimilarItem[]> => {
      const { data } = await api.GET("/api/v1/glossary/similar", {
        params: {
          query: {
            name: trimmed,
            folder_id: folderId,
            ...(excludeTermId === null
              ? {}
              : { exclude_term_id: excludeTermId }),
          },
        },
      });
      if (data === undefined)
        throw new Error("GET /glossary/similar had no body");
      return data.items;
    },
    staleTime: 30_000,
  });
}

/**
 * The approved terms the caller may see whose name matches `q`, for the related-terms picker.
 * Asked from two characters on, one page of 20.
 */
export function useRelatedTermOptions(q: string) {
  const api = useApi();
  const trimmed = q.trim();
  return useQuery({
    queryKey: glossaryKeys.relatedOptions(trimmed),
    enabled: trimmed.length >= RELATED_MIN_CHARS,
    queryFn: async (): Promise<GlossaryTermListItem[]> => {
      const { data } = await api.GET("/api/v1/glossary/terms", {
        params: { query: { q: trimmed, limit: RELATED_PAGE_SIZE } },
      });
      if (data === undefined)
        throw new Error("GET /glossary/terms had no body");
      return data.items;
    },
    staleTime: 30_000,
  });
}

/**
 * What a change with `body` would be: minor or breaking, the reasons and the provisional version.
 * Writes nothing. Pass `null` to ask nothing (the form is not changed or not complete yet).
 */
export function useChangeCheck(
  termId: string,
  body: GlossaryTermProposal | null,
) {
  const api = useApi();
  return useQuery({
    queryKey: glossaryKeys.changeCheck(termId, body),
    enabled: body !== null,
    queryFn: async (): Promise<GlossaryChangeCheck> => {
      if (body === null) throw new Error("change check without a body");
      const { data } = await api.POST(
        "/api/v1/glossary/terms/{term_id}/change-check",
        { params: { path: { term_id: termId } }, body },
      );
      if (data === undefined)
        throw new Error("POST /glossary/terms/{id}/change-check had no body");
      return data;
    },
    staleTime: 60_000,
  });
}

/** Propose a new term in a folder; it starts as a proposal for the folder's approvers. */
export function useProposeTerm() {
  const api = useApi();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: {
      folderId: string;
      body: GlossaryTermProposal;
    }): Promise<GlossaryTerm> => {
      const { data } = await api.POST(
        "/api/v1/glossary/folders/{folder_id}/terms",
        { params: { path: { folder_id: input.folderId } }, body: input.body },
      );
      if (data === undefined)
        throw new Error("POST /glossary/folders/{id}/terms had no body");
      return data;
    },
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: glossaryKeys.all }),
  });
}

/** Propose a change to an approved term: the full new content, classified by the server. */
export function useProposeChange(termId: string) {
  const api = useApi();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (body: GlossaryTermProposal): Promise<GlossaryTerm> => {
      const { data } = await api.POST(
        "/api/v1/glossary/terms/{term_id}/proposals",
        { params: { path: { term_id: termId } }, body },
      );
      if (data === undefined)
        throw new Error("POST /glossary/terms/{id}/proposals had no body");
      return data;
    },
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: glossaryKeys.all }),
  });
}
