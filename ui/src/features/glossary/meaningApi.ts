// Reads and writes for bound meaning (Phase 22): the folder's mandatory binding switch, Where used,
// the approver's impact preview, a version's meanings and the glossary updates of contract editors.
// Every list is a keyset list without a total: the server trims each page to what the caller may
// see, and the screens never count. Query keys start with "glossary" so the glossary's one
// invalidation refreshes them too.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouteContext } from "@tanstack/react-router";
import type { components } from "@/api/schema.gen";
import { useCursorList } from "@/lib/useCursorList";

type Schemas = components["schemas"];
export type GlossaryPolicy = Schemas["GlossaryPolicyOut"];
export type GlossaryPolicyLevel = Schemas["GlossaryPolicyLevelOut"];
export type GlossaryPolicyMode = Schemas["GlossaryPolicyIn"]["mode"];
export type TermUsagePage = Schemas["GlossaryTermUsagePageOut"];
export type TermUsageItem = Schemas["GlossaryTermUsageItemOut"];
export type ImpactPage = Schemas["GlossaryImpactPageOut"];
export type ImpactContract = Schemas["GlossaryImpactContractOut"];
/** One contract of the preview and the list it belongs to. */
export type ImpactRow = {
  kind: "bound" | "new_matches";
  contract: ImpactContract;
};
export type VersionMeanings = Schemas["ContractVersionMeaningsOut"];
export type ContractMeaning = Schemas["ContractMeaningOut"];
export type ContractGlossaryUpdates = Schemas["ContractGlossaryUpdatesOut"];
export type GlossaryUpdate = Schemas["ContractGlossaryUpdateOut"];
export type GlossaryUpdatesItem = Schemas["ContractsGlossaryUpdatesItemOut"];
export type GlossaryUpdatesPage = Schemas["ContractsGlossaryUpdatesPageOut"];

export const meaningKeys = {
  policy: (folderId: string) => ["glossary", "policy", folderId] as const,
  usage: (termId: string) => ["glossary", "terms", "usage", termId] as const,
  impact: (versionId: string) => ["glossary", "impact", versionId] as const,
  meanings: (contractId: string, ref: string) =>
    ["glossary", "meanings", contractId, ref] as const,
  contractUpdates: (contractId: string) =>
    ["glossary", "contract-updates", contractId] as const,
  homeUpdates: ["glossary", "home-updates"] as const,
};

export const USAGE_PAGE_SIZE = 50;

function useApi() {
  return useRouteContext({ from: "__root__" }).api;
}

/** The folder's own switch and the effective levels from the folder chain. */
export function useGlossaryPolicy(folderId: string, enabled = true) {
  const api = useApi();
  return useQuery({
    queryKey: meaningKeys.policy(folderId),
    enabled,
    queryFn: async (): Promise<GlossaryPolicy> => {
      const { data } = await api.GET(
        "/api/v1/validation/folders/{folder_id}/glossary-policy",
        { params: { path: { folder_id: folderId } } },
      );
      if (data === undefined)
        throw new Error("GET /folders/{id}/glossary-policy had no body");
      return data;
    },
  });
}

/** Sets the folder's level; a level weaker than a folder above is refused (409). */
export function useSetGlossaryPolicy(folderId: string) {
  const api = useApi();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (mode: GlossaryPolicyMode): Promise<GlossaryPolicy> => {
      const { data } = await api.PUT(
        "/api/v1/validation/folders/{folder_id}/glossary-policy",
        { params: { path: { folder_id: folderId } }, body: { mode } },
      );
      if (data === undefined)
        throw new Error("PUT /folders/{id}/glossary-policy had no body");
      return data;
    },
    onSuccess: (data) => {
      queryClient.setQueryData(meaningKeys.policy(folderId), data);
      return queryClient.invalidateQueries({
        queryKey: ["glossary", "policy"],
      });
    },
  });
}

/** Removes the folder's own level, so it only inherits. */
export function useClearGlossaryPolicy(folderId: string) {
  const api = useApi();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (): Promise<void> => {
      await api.DELETE(
        "/api/v1/validation/folders/{folder_id}/glossary-policy",
        { params: { path: { folder_id: folderId } } },
      );
    },
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: ["glossary", "policy"] }),
  });
}

/** The published contracts the caller may read that bind the term, page by page. */
export function useTermUsage(termId: string) {
  const api = useApi();
  return useCursorList<TermUsageItem, TermUsagePage>({
    queryKey: meaningKeys.usage(termId),
    fetchPage: async (cursor) => {
      const { data } = await api.GET("/api/v1/glossary/terms/{term_id}/usage", {
        params: {
          path: { term_id: termId },
          query: {
            limit: USAGE_PAGE_SIZE,
            ...(cursor === null ? {} : { cursor }),
          },
        },
      });
      if (data === undefined)
        throw new Error("GET /glossary/terms/{id}/usage had no body");
      return data;
    },
  });
}

/**
 * The visible Latest contracts a pending proposal would affect. A page can be empty while
 * `next_cursor` is set (contracts remain to be checked), so "Show more" stays offered.
 */
export function useProposalImpact(versionId: string, enabled: boolean) {
  const api = useApi();
  return useCursorList<ImpactRow, ImpactPage & { items: ImpactRow[] }>({
    queryKey: meaningKeys.impact(versionId),
    enabled,
    fetchPage: async (cursor) => {
      const { data } = await api.GET(
        "/api/v1/glossary/proposals/{version_id}/impact",
        {
          params: {
            path: { version_id: versionId },
            query: cursor === null ? {} : { cursor },
          },
        },
      );
      if (data === undefined)
        throw new Error("GET /glossary/proposals/{id}/impact had no body");
      // The shared cursor hook flattens `items`; each row keeps the list it came from.
      return {
        ...data,
        items: [
          ...data.bound.map((contract) => ({
            kind: "bound" as const,
            contract,
          })),
          ...data.new_matches.map((contract) => ({
            kind: "new_matches" as const,
            contract,
          })),
        ],
      };
    },
  });
}

/** Every bound column's meaning in one version (the version page's chips). */
export function useVersionMeanings(contractId: string, ref: string) {
  const api = useApi();
  return useQuery({
    queryKey: meaningKeys.meanings(contractId, ref),
    queryFn: async (): Promise<VersionMeanings> => {
      const { data } = await api.GET(
        "/api/v1/contracts/contracts/{contract_id}/versions/{ref}/meanings",
        { params: { path: { contract_id: contractId, ref } } },
      );
      if (data === undefined)
        throw new Error(
          "GET /contracts/{id}/versions/{ref}/meanings had no body",
        );
      return data;
    },
  });
}

/** The bound terms of one contract that moved to a newer major or were deprecated (editors). */
export function useContractGlossaryUpdates(
  contractId: string,
  enabled: boolean,
) {
  const api = useApi();
  return useQuery({
    queryKey: meaningKeys.contractUpdates(contractId),
    enabled,
    queryFn: async (): Promise<ContractGlossaryUpdates> => {
      const { data } = await api.GET(
        "/api/v1/contracts/contracts/{contract_id}/glossary-updates",
        { params: { path: { contract_id: contractId } } },
      );
      if (data === undefined)
        throw new Error("GET /contracts/{id}/glossary-updates had no body");
      return data;
    },
  });
}

/** For Home: the contracts the caller may edit whose bound terms moved on, page by page. */
export function useHomeGlossaryUpdates(enabled: boolean) {
  const api = useApi();
  return useCursorList<GlossaryUpdatesItem, GlossaryUpdatesPage>({
    queryKey: meaningKeys.homeUpdates,
    enabled,
    fetchPage: async (cursor) => {
      const { data } = await api.GET("/api/v1/contracts/glossary-updates", {
        params: { query: cursor === null ? {} : { cursor } },
      });
      if (data === undefined)
        throw new Error("GET /contracts/glossary-updates had no body");
      return data;
    },
  });
}
