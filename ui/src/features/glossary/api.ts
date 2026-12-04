// Glossary term reads over the typed client. Every query key starts with "glossary", so one
// invalidation refreshes the list, a term and its versions. The list is a keyset list without a
// total (GET /glossary/terms answers only the terms the caller may see).
import {
  keepPreviousData,
  useMutation,
  useQueries,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useRouteContext } from "@tanstack/react-router";
import { useCallback } from "react";
import type { paths } from "@/api/schema.gen";
import type {
  GlossaryAbbreviation,
  GlossaryAbbreviationIn,
  GlossaryAbbreviationList,
  GlossaryApproveBody,
  GlossaryCandidate,
  GlossaryCandidateItem,
  GlossaryCandidateList,
  GlossaryCandidateMeaningIn,
  GlossaryCandidatePromoted,
  GlossaryCandidatePromoteIn,
  GlossaryCandidateSource,
  GlossaryChangeCheck,
  GlossaryImport,
  GlossaryMyProposalItem,
  GlossaryMyProposals,
  GlossaryNotices,
  GlossaryOverdue,
  GlossaryOverdueItem,
  GlossaryProposalDetail,
  GlossaryReviewQueue,
  GlossaryReviewQueueItem,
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
import type { TermMatches, TermMatchesBody } from "./picker/glossaryHints";

type ListQuery = NonNullable<
  paths["/api/v1/glossary/terms"]["get"]["parameters"]["query"]
>;

/** The list filters the screens send; the hook adds the page size and the cursor. */
export type TermListParams = Omit<ListQuery, "limit" | "cursor">;

type CandidateQuery = NonNullable<
  paths["/api/v1/glossary/candidates"]["get"]["parameters"]["query"]
>;

/** The candidate filters: the state and, when set, the search text (the queue and the merge
 * search) and the Organization folder (the merge search). */
export type CandidateListParams = {
  state: NonNullable<CandidateQuery["state"]>;
  q?: string;
  partitionFolderId?: string;
};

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
  reviewQueue: ["glossary", "review-queue", "list"] as const,
  reviewSummary: ["glossary", "review-queue", "summary"] as const,
  proposal: (versionId: string) => ["glossary", "proposal", versionId] as const,
  myProposals: ["glossary", "my-proposals"] as const,
  overdue: ["glossary", "overdue"] as const,
  /** Home asks one short page; the key carries its size so it never mixes with a longer list. */
  overdueHome: ["glossary", "overdue", "home"] as const,
  notices: ["glossary", "notices"] as const,
  abbreviations: (organizationId: string | null, q: string) =>
    ["glossary", "abbreviations", { organizationId, q }] as const,
  termMatches: (body: TermMatchesBody | null) =>
    ["glossary", "term-matches", body] as const,
  suggestions: (q: string) => ["glossary", "suggestions", q] as const,
  candidates: (params: CandidateListParams) =>
    ["glossary", "candidates", "list", params] as const,
  candidate: (id: string) => ["glossary", "candidates", "detail", id] as const,
};

export const TERM_PAGE_SIZE = 50;
/** A term has few versions: one page of the API's maximum holds them all in practice. */
export const VERSION_PAGE_SIZE = 100;
export const HISTORY_PAGE_SIZE = 50;
export const REVIEW_PAGE_SIZE = 50;
export const PERSONAL_PAGE_SIZE = 50;
export const ABBREVIATION_PAGE_SIZE = 50;
export const CANDIDATE_PAGE_SIZE = 50;
/** Home shows at most this many rows per glossary task card. */
export const HOME_ROWS = 5;
/** The nav count pill asks again this often (and when the window regains focus). */
export const REVIEW_SUMMARY_REFRESH_MS = 60_000;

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

/**
 * The names of the terms with these ids that the caller may see (a hidden one is a 404 and is left
 * out), for related terms the screen holds only as ids. Undefined until every answer is in.
 */
export function useTermNames(
  ids: readonly string[],
): ReadonlyMap<string, string> | undefined {
  const api = useApi();
  return useQueries({
    queries: ids.map((id) => ({
      queryKey: glossaryKeys.term(id),
      queryFn: async (): Promise<GlossaryTerm> => {
        const { data } = await api.GET("/api/v1/glossary/terms/{term_id}", {
          params: { path: { term_id: id } },
        });
        if (data === undefined)
          throw new Error("GET /glossary/terms/{id} had no body");
        return data;
      },
      retry: false,
    })),
    combine: (results) =>
      results.some((result) => result.isPending)
        ? undefined
        : new Map(
            results.flatMap((result) =>
              result.data ? [[result.data.id, result.data.name] as const] : [],
            ),
          ),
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
    queryFn: async (): Promise<{
      items: GlossaryTermListItem[];
      /** More terms match than the one page holds. */
      more: boolean;
    }> => {
      const { data } = await api.GET("/api/v1/glossary/terms", {
        params: { query: { q: trimmed, limit: RELATED_PAGE_SIZE } },
      });
      if (data === undefined)
        throw new Error("GET /glossary/terms had no body");
      return { items: data.items, more: Boolean(data.next_cursor) };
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

/**
 * The proposals the caller may approve or reject, oldest first, in keyset pages ("Load more
 * proposals"). A caller without approve rights gets an empty page.
 */
export function useReviewQueue(enabled = true) {
  const api = useApi();
  return useCursorList<GlossaryReviewQueueItem, GlossaryReviewQueue>({
    queryKey: glossaryKeys.reviewQueue,
    enabled,
    fetchPage: async (cursor) => {
      const { data } = await api.GET("/api/v1/glossary/review-queue", {
        params: {
          query: {
            limit: REVIEW_PAGE_SIZE,
            ...(cursor === null ? {} : { cursor }),
          },
        },
      });
      if (data === undefined)
        throw new Error("GET /glossary/review-queue had no body");
      return data;
    },
  });
}

/**
 * How many proposals wait for the caller, counted by the server up to 100 (the pill reads "99+"
 * above 99). Asked every 60 seconds and when the window regains focus; every glossary write
 * invalidates it with the other glossary queries.
 */
export function useReviewQueueSummary(enabled = true) {
  const api = useApi();
  return useQuery({
    queryKey: glossaryKeys.reviewSummary,
    enabled,
    queryFn: async (): Promise<number> => {
      const { data } = await api.GET("/api/v1/glossary/review-queue/summary");
      if (data === undefined)
        throw new Error("GET /glossary/review-queue/summary had no body");
      return data.pending;
    },
    refetchInterval: REVIEW_SUMMARY_REFRESH_MS,
    refetchOnWindowFocus: true,
  });
}

/** Everything the review page shows for one proposal; a hidden or unknown one is a 404. */
export function useProposal(versionId: string, enabled = true) {
  const api = useApi();
  return useQuery({
    queryKey: glossaryKeys.proposal(versionId),
    enabled,
    queryFn: async (): Promise<GlossaryProposalDetail> => {
      const { data } = await api.GET(
        "/api/v1/glossary/proposals/{version_id}",
        {
          params: { path: { version_id: versionId } },
        },
      );
      if (data === undefined)
        throw new Error("GET /glossary/proposals/{id} had no body");
      return data;
    },
  });
}

/**
 * Refresh every glossary query after a decision on a proposal, except that proposal's impact
 * preview (`meaningKeys.impact`). The preview answers only while the proposal is pending, so a
 * refetch from the still open dialog would get a 409. The decided proposal's preview is never
 * shown again, so its pages are left as they are.
 */
function refreshAfterDecision(
  queryClient: ReturnType<typeof useQueryClient>,
  versionId: string,
) {
  const impactKey = ["glossary", "impact", versionId];
  return queryClient.invalidateQueries({
    queryKey: glossaryKeys.all,
    predicate: (query) =>
      JSON.stringify(query.queryKey) !== JSON.stringify(impactKey),
  });
}

/**
 * Approve a proposal with the chosen change type (omitted for a new term) and review date. The
 * queue, the count, the proposal and the term refresh with every other glossary query.
 */
export function useApproveProposal(versionId: string) {
  const api = useApi();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (body: GlossaryApproveBody): Promise<GlossaryTerm> => {
      const { data } = await api.POST(
        "/api/v1/glossary/proposals/{version_id}/approve",
        { params: { path: { version_id: versionId } }, body },
      );
      if (data === undefined)
        throw new Error("POST /glossary/proposals/{id}/approve had no body");
      return data;
    },
    onSuccess: () => refreshAfterDecision(queryClient, versionId),
  });
}

/** Reject a proposal with the reason its proposer reads. */
export function useRejectProposal(versionId: string) {
  const api = useApi();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (reason: string): Promise<GlossaryTerm> => {
      const { data } = await api.POST(
        "/api/v1/glossary/proposals/{version_id}/reject",
        { params: { path: { version_id: versionId } }, body: { reason } },
      );
      if (data === undefined)
        throw new Error("POST /glossary/proposals/{id}/reject had no body");
      return data;
    },
    onSuccess: () => refreshAfterDecision(queryClient, versionId),
  });
}

/** The caller's own proposals, newest first, in keyset pages ("Load more proposals"). */
export function useMyProposals() {
  const api = useApi();
  return useCursorList<GlossaryMyProposalItem, GlossaryMyProposals>({
    queryKey: glossaryKeys.myProposals,
    fetchPage: async (cursor) => {
      const { data } = await api.GET("/api/v1/glossary/my-proposals", {
        params: {
          query: {
            limit: PERSONAL_PAGE_SIZE,
            ...(cursor === null ? {} : { cursor }),
          },
        },
      });
      if (data === undefined)
        throw new Error("GET /glossary/my-proposals had no body");
      return data;
    },
  });
}

/**
 * Approved terms the caller owns or approves whose review date has passed, most overdue first, in
 * keyset pages. Pass `enabled` false for a caller who neither proposes nor approves anywhere.
 */
export function useOverdue(enabled = true) {
  const api = useApi();
  return useCursorList<GlossaryOverdueItem, GlossaryOverdue>({
    queryKey: glossaryKeys.overdue,
    enabled,
    fetchPage: async (cursor) => {
      const { data } = await api.GET("/api/v1/glossary/overdue", {
        params: {
          query: {
            limit: PERSONAL_PAGE_SIZE,
            ...(cursor === null ? {} : { cursor }),
          },
        },
      });
      if (data === undefined)
        throw new Error("GET /glossary/overdue had no body");
      return data;
    },
  });
}

/** The first overdue terms for the Home card: one page of HOME_ROWS. */
export function useOverdueHome(enabled: boolean) {
  const api = useApi();
  return useQuery({
    queryKey: glossaryKeys.overdueHome,
    enabled,
    queryFn: async (): Promise<GlossaryOverdue> => {
      const { data } = await api.GET("/api/v1/glossary/overdue", {
        params: { query: { limit: HOME_ROWS } },
      });
      if (data === undefined)
        throw new Error("GET /glossary/overdue had no body");
      return data;
    },
  });
}

/**
 * Decisions on the caller's proposals from the last 30 days that the caller has not dismissed,
 * newest first: one page of HOME_ROWS for the Home card. In-app only; nothing is e-mailed.
 */
export function useNotices(enabled: boolean) {
  const api = useApi();
  return useQuery({
    queryKey: glossaryKeys.notices,
    enabled,
    queryFn: async (): Promise<GlossaryNotices> => {
      const { data } = await api.GET("/api/v1/glossary/notices", {
        params: { query: { limit: HOME_ROWS } },
      });
      if (data === undefined)
        throw new Error("GET /glossary/notices had no body");
      return data;
    },
  });
}

/**
 * Dismiss one decision notice. The row leaves the Home card at once; a failure puts it back. A
 * success asks the server again, so a sixth notice moves up.
 */
export function useDismissNotice() {
  const api = useApi();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (versionId: string): Promise<void> => {
      await api.POST("/api/v1/glossary/notices/{version_id}/dismiss", {
        params: { path: { version_id: versionId } },
      });
    },
    onMutate: async (versionId) => {
      await queryClient.cancelQueries({ queryKey: glossaryKeys.notices });
      const before = queryClient.getQueryData<GlossaryNotices>(
        glossaryKeys.notices,
      );
      if (before !== undefined)
        queryClient.setQueryData<GlossaryNotices>(glossaryKeys.notices, {
          ...before,
          items: before.items.filter((item) => item.version_id !== versionId),
        });
      return { before };
    },
    onError: (_error, _versionId, context) => {
      if (context?.before !== undefined)
        queryClient.setQueryData(glossaryKeys.notices, context.before);
    },
    onSettled: () =>
      queryClient.invalidateQueries({ queryKey: glossaryKeys.notices }),
  });
}

/**
 * Confirm an approved term is still valid: the review date moves 12 months on, no new version.
 * Every glossary query refreshes (the term, the lists, the Home cards).
 */
export function useConfirmTerm(termId: string) {
  const api = useApi();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (): Promise<GlossaryTerm> => {
      const { data } = await api.POST(
        "/api/v1/glossary/terms/{term_id}/confirm",
        { params: { path: { term_id: termId } }, body: null },
      );
      if (data === undefined)
        throw new Error("POST /glossary/terms/{id}/confirm had no body");
      return data;
    },
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: glossaryKeys.all }),
  });
}

/** Withdraw the caller's own pending proposal; it leaves the queue and the count. */
export function useWithdrawProposal() {
  const api = useApi();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (versionId: string): Promise<GlossaryTerm> => {
      const { data } = await api.POST(
        "/api/v1/glossary/proposals/{version_id}/withdraw",
        { params: { path: { version_id: versionId } } },
      );
      if (data === undefined)
        throw new Error("POST /glossary/proposals/{id}/withdraw had no body");
      return data;
    },
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: glossaryKeys.all }),
  });
}

/** Deprecate an approved term for good; it keeps answering at its address. */
export function useDeprecateTerm(termId: string) {
  const api = useApi();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (): Promise<GlossaryTerm> => {
      const { data } = await api.POST(
        "/api/v1/glossary/terms/{term_id}/deprecate",
        { params: { path: { term_id: termId } }, body: null },
      );
      if (data === undefined)
        throw new Error("POST /glossary/terms/{id}/deprecate had no body");
      return data;
    },
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: glossaryKeys.all }),
  });
}

/**
 * Check a CSV or JSON file of terms against a folder (`dryRun` true: nothing is written), or import
 * every row of it as a proposal (`dryRun` false; all or nothing). The body is the file's own bytes
 * with its media type; the API caps, parses and checks it. A real import refreshes every glossary
 * query.
 */
export function useImportTerms() {
  const api = useApi();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: {
      folderId: string;
      file: Blob;
      mediaType: "text/csv" | "application/json";
      dryRun: boolean;
    }): Promise<GlossaryImport> => {
      const { data } = await api.POST(
        "/api/v1/glossary/folders/{folder_id}/imports",
        {
          params: {
            path: { folder_id: input.folderId },
            query: { dry_run: input.dryRun },
          },
          headers: { "Content-Type": input.mediaType },
          body: "",
          bodySerializer: () => input.file,
        },
      );
      if (data === undefined)
        throw new Error("POST /glossary/folders/{id}/imports had no body");
      return data;
    },
    onSuccess: (_result, input) =>
      input.dryRun
        ? undefined
        : queryClient.invalidateQueries({ queryKey: glossaryKeys.all }),
  });
}

/**
 * The built-in abbreviations plus the list of `organizationId` (null: the lists of every
 * Organization the caller reads), by short form, in keyset pages with no total. Pass `enabled`
 * false until the Organization is known.
 */
export function useAbbreviations(
  organizationId: string | null,
  q: string,
  enabled = true,
) {
  const api = useApi();
  return useCursorList<GlossaryAbbreviation, GlossaryAbbreviationList>({
    queryKey: glossaryKeys.abbreviations(organizationId, q),
    enabled,
    fetchPage: async (cursor) => {
      const { data } = await api.GET("/api/v1/glossary/abbreviations", {
        params: {
          query: {
            ...(organizationId === null
              ? {}
              : { organization_id: organizationId }),
            ...(q === "" ? {} : { q }),
            limit: ABBREVIATION_PAGE_SIZE,
            ...(cursor === null ? {} : { cursor }),
          },
        },
      });
      if (data === undefined)
        throw new Error("GET /glossary/abbreviations had no body");
      return data;
    },
  });
}

/**
 * Add a short form to an Organization's list. Search of the Organization's terms changes with it,
 * so every glossary query refreshes.
 */
export function useAddAbbreviation(organizationId: string) {
  const api = useApi();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (
      body: GlossaryAbbreviationIn,
    ): Promise<GlossaryAbbreviation> => {
      const { data } = await api.POST(
        "/api/v1/glossary/organizations/{organization_id}/abbreviations",
        { params: { path: { organization_id: organizationId } }, body },
      );
      if (data === undefined)
        throw new Error(
          "POST /glossary/organizations/{id}/abbreviations had no body",
        );
      return data;
    },
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: glossaryKeys.all }),
  });
}

/** Remove a short form from an Organization's list (built-in ones cannot be removed). */
export function useRemoveAbbreviation(organizationId: string) {
  const api = useApi();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (abbreviationId: string): Promise<void> => {
      await api.DELETE(
        "/api/v1/glossary/organizations/{organization_id}/abbreviations/{abbreviation_id}",
        {
          params: {
            path: {
              organization_id: organizationId,
              abbreviation_id: abbreviationId,
            },
          },
        },
      );
    },
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: glossaryKeys.all }),
  });
}

/** How long a term-matches answer or a suggestion list is reused before it is asked again. */
const HINT_STALE_MS = 30_000;

/**
 * Look-alike terms per column name and the pinned spec per binding, for the editor's glossary
 * hints. Pass `null` to ask nothing. The previous answer stays while a new one loads, so the
 * hints do not flicker while the author types.
 */
export function useTermMatches(body: TermMatchesBody | null) {
  const api = useApi();
  return useQuery({
    queryKey: glossaryKeys.termMatches(body),
    enabled: body !== null,
    queryFn: async (): Promise<TermMatches> => {
      if (body === null) throw new Error("term matches without a body");
      const { data } = await api.POST("/api/v1/glossary/term-matches", {
        body,
      });
      if (data === undefined)
        throw new Error("POST /glossary/term-matches had no body");
      return data;
    },
    placeholderData: keepPreviousData,
    staleTime: HINT_STALE_MS,
    retry: false,
  });
}

/** At most this many terms are suggested while typing a column name. */
export const SUGGESTION_LIMIT = 10;
/** A column-name prefix shorter than this asks nothing. */
export const SUGGESTION_MIN_CHARS = 2;

/**
 * A fetcher for the editor's column-name suggestions: approved terms first, then proposed ones,
 * matching `q` (name, synonym, abbreviation or meaning), at most SUGGESTION_LIMIT. Answers are
 * cached per prefix, so typing back and forth asks the list route once per prefix.
 */
export function useTermSuggestionFetcher(): (
  q: string,
) => Promise<GlossaryTermListItem[]> {
  const api = useApi();
  const queryClient = useQueryClient();
  return useCallback(
    (q: string) =>
      queryClient.query({
        queryKey: glossaryKeys.suggestions(q),
        queryFn: async () => {
          const page = async (state?: "proposed") => {
            const { data } = await api.GET("/api/v1/glossary/terms", {
              params: {
                query: {
                  q,
                  limit: SUGGESTION_LIMIT,
                  ...(state ? { state } : {}),
                },
              },
            });
            return data?.items ?? [];
          };
          const [approved, proposed] = await Promise.all([
            page(),
            page("proposed"),
          ]);
          const seen = new Set<string>();
          return [...approved, ...proposed]
            .filter((term) => !seen.has(term.id) && seen.add(term.id))
            .slice(0, SUGGESTION_LIMIT);
        },
        staleTime: HINT_STALE_MS,
      }),
    [api, queryClient],
  );
}

/**
 * The glossary candidates the caller may see in one state, in keyset pages ("Show more
 * candidates") with no total. The server lists a candidate only through evidence the caller may
 * read. Pass `enabled` false while nothing shows the list (the merge dialog is closed).
 */
export function useCandidateList(filters: CandidateListParams, enabled = true) {
  const api = useApi();
  return useCursorList<GlossaryCandidateItem, GlossaryCandidateList>({
    queryKey: glossaryKeys.candidates(filters),
    enabled,
    fetchPage: async (cursor) => {
      const { data } = await api.GET("/api/v1/glossary/candidates", {
        params: {
          query: {
            state: filters.state,
            ...(filters.q === undefined ? {} : { q: filters.q }),
            ...(filters.partitionFolderId === undefined
              ? {}
              : { partition_folder_id: filters.partitionFolderId }),
            limit: CANDIDATE_PAGE_SIZE,
            ...(cursor === null ? {} : { cursor }),
          },
        },
      });
      if (data === undefined)
        throw new Error("GET /glossary/candidates had no body");
      return data;
    },
  });
}

/** One candidate with the evidence the caller may read; unknown and hidden are both a 404. */
export function useCandidate(id: string) {
  const api = useApi();
  return useQuery({
    queryKey: glossaryKeys.candidate(id),
    queryFn: async (): Promise<GlossaryCandidate> => {
      const { data } = await api.GET(
        "/api/v1/glossary/candidates/{candidate_id}",
        { params: { path: { candidate_id: id } } },
      );
      if (data === undefined)
        throw new Error("GET /glossary/candidates/{id} had no body");
      return data;
    },
  });
}

/** The media types a candidate source upload sends: the file's own bytes, as CSV or JSON. */
export type CandidateSourceMediaType = "text/csv" | "application/json";

/**
 * Check a column inventory (a `contractum-catalog` export, a JSON array or a CSV file) against a
 * folder (`dryRun` true: nothing is stored), or store it as a candidate source (`dryRun` false;
 * all or nothing). The body is the file's own bytes with its media type; the API caps, parses and
 * checks it. A stored upload refreshes the candidate queries (the candidates themselves appear
 * after the next detection pass).
 */
export function useCandidateSourceUpload() {
  const api = useApi();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: {
      folderId: string;
      file: Blob;
      mediaType: CandidateSourceMediaType;
      dryRun: boolean;
    }): Promise<GlossaryCandidateSource> => {
      const { data } = await api.POST(
        "/api/v1/glossary/folders/{folder_id}/candidate-sources",
        {
          params: {
            path: { folder_id: input.folderId },
            query: { dry_run: input.dryRun },
          },
          headers: { "Content-Type": input.mediaType },
          body: "",
          bodySerializer: () => input.file,
        },
      );
      if (data === undefined)
        throw new Error(
          "POST /glossary/folders/{id}/candidate-sources had no body",
        );
      return data;
    },
    onSuccess: (_result, input) =>
      input.dryRun
        ? undefined
        : queryClient.invalidateQueries({
            queryKey: ["glossary", "candidates"],
          }),
  });
}

/** Every candidate query (the lists in each state and every detail): one decision refreshes all. */
const CANDIDATE_QUERIES = ["glossary", "candidates"] as const;

/**
 * Fix the meaning of an open candidate: send only the parts to change, null clears one. The
 * candidate lists and details refresh.
 */
export function useUpdateCandidateMeaning(candidateId: string) {
  const api = useApi();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (
      body: GlossaryCandidateMeaningIn,
    ): Promise<GlossaryCandidate> => {
      const { data } = await api.PATCH(
        "/api/v1/glossary/candidates/{candidate_id}",
        { params: { path: { candidate_id: candidateId } }, body },
      );
      if (data === undefined)
        throw new Error("PATCH /glossary/candidates/{id} had no body");
      return data;
    },
    // A refusal (the candidate was decided meanwhile) refreshes it too. Not awaited, so the
    // screen moves on (to the target or the queue) before the closed candidate reloads.
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: CANDIDATE_QUERIES });
    },
  });
}

/**
 * Merge an open candidate into another open candidate of the same Organization. The answer is the
 * target, which now holds the columns; the merged candidate is no longer visible.
 */
export function useMergeCandidate(candidateId: string) {
  const api = useApi();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (intoId: string): Promise<GlossaryCandidate> => {
      const { data } = await api.POST(
        "/api/v1/glossary/candidates/{candidate_id}/merge",
        {
          params: { path: { candidate_id: candidateId } },
          body: { into_candidate_id: intoId },
        },
      );
      if (data === undefined)
        throw new Error("POST /glossary/candidates/{id}/merge had no body");
      return data;
    },
    // A refusal (the candidate was decided meanwhile) refreshes it too. Not awaited, so the
    // screen moves on (to the target or the queue) before the closed candidate reloads.
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: CANDIDATE_QUERIES });
    },
  });
}

/** Dismiss an open candidate for good, with the reason the stewards read. */
export function useDismissCandidate(candidateId: string) {
  const api = useApi();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (reason: string): Promise<GlossaryCandidate> => {
      const { data } = await api.POST(
        "/api/v1/glossary/candidates/{candidate_id}/dismiss",
        { params: { path: { candidate_id: candidateId } }, body: { reason } },
      );
      if (data === undefined)
        throw new Error("POST /glossary/candidates/{id}/dismiss had no body");
      return data;
    },
    // A refusal (the candidate was decided meanwhile) refreshes it too. Not awaited, so the
    // screen moves on (to the target or the queue) before the closed candidate reloads.
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: CANDIDATE_QUERIES });
    },
  });
}

/**
 * Promote an open candidate to a new Proposed term in a folder of its Organization: the propose
 * route's fields plus the folder. The term then waits in the normal review queue; nothing is
 * approved or bound. Every glossary query refreshes (the queue, the term lists, the candidates).
 */
export function usePromoteCandidate(candidateId: string) {
  const api = useApi();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (
      body: GlossaryCandidatePromoteIn,
    ): Promise<GlossaryCandidatePromoted> => {
      const { data } = await api.POST(
        "/api/v1/glossary/candidates/{candidate_id}/promote",
        { params: { path: { candidate_id: candidateId } }, body },
      );
      if (data === undefined)
        throw new Error("POST /glossary/candidates/{id}/promote had no body");
      return data;
    },
    // Not awaited, so the steward lands on the new term before the candidate reloads.
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: glossaryKeys.all });
    },
  });
}
