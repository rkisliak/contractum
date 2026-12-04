// The glossary hooks on their own, over the real typed client: a 2xx without a body is an error
// (never an empty screen), keyset lists send the cursor and only the filters that are set, and a
// refused notice dismissal puts the row back.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import { createApiClient } from "@/api/client";
import { http, HttpResponse, server } from "@/test/msw";
import { testConfig } from "@/test/renderApp";
import * as api from "./api";
import * as meaning from "./meaningApi";

const client = createApiClient(testConfig);
vi.mock("@tanstack/react-router", async (original) => ({
  ...(await original<typeof import("@tanstack/react-router")>()),
  useRouteContext: () => ({ api: client }),
}));

function run<T>(hook: () => T) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
  return { queryClient, ...renderHook(hook, { wrapper }) };
}

/** Every request answers 204; the requests are recorded as "METHOD path?query". */
function noBodies() {
  const seen: string[] = [];
  server.use(
    http.all("*/api/v1/*", ({ request }) => {
      const url = new URL(request.url);
      seen.push(`${request.method} ${url.pathname}${url.search}`);
      return new HttpResponse(null, { status: 204 });
    }),
  );
  return seen;
}

const G = "/api/v1/glossary";

describe("a successful answer without a body", () => {
  const queries: [string, () => unknown, string][] = [
    ["useTermList", () => api.useTermList({}), `GET ${G}/terms`],
    ["useTerm", () => api.useTerm("t"), `GET ${G}/terms/t`],
    [
      "useTermVersion",
      () => api.useTermVersion("t", "2"),
      `GET ${G}/terms/t/versions/2`,
    ],
    [
      "useTermVersions",
      () => api.useTermVersions("t"),
      `GET ${G}/terms/t/versions`,
    ],
    [
      "useTermHistory",
      () => api.useTermHistory("t", true),
      `GET ${G}/terms/t/history`,
    ],
    [
      "useSimilarTerms",
      () => api.useSimilarTerms("abc", "f", "x"),
      `GET ${G}/similar?name=abc&folder_id=f&exclude_term_id=x`,
    ],
    [
      "useRelatedTermOptions",
      () => api.useRelatedTermOptions("ab"),
      `GET ${G}/terms?q=ab`,
    ],
    [
      "useChangeCheck",
      () => api.useChangeCheck("t", {} as never),
      `POST ${G}/terms/t/change-check`,
    ],
    ["useReviewQueue", () => api.useReviewQueue(), `GET ${G}/review-queue`],
    [
      "useReviewQueueSummary",
      () => api.useReviewQueueSummary(),
      `GET ${G}/review-queue/summary`,
    ],
    ["useProposal", () => api.useProposal("v"), `GET ${G}/proposals/v`],
    ["useMyProposals", () => api.useMyProposals(), `GET ${G}/my-proposals`],
    ["useOverdue", () => api.useOverdue(), `GET ${G}/overdue`],
    ["useOverdueHome", () => api.useOverdueHome(true), `GET ${G}/overdue`],
    ["useNotices", () => api.useNotices(true), `GET ${G}/notices`],
    [
      "useAbbreviations",
      () => api.useAbbreviations(null, ""),
      `GET ${G}/abbreviations?limit=50`,
    ],
    [
      "useTermMatches",
      () => api.useTermMatches({} as never),
      `POST ${G}/term-matches`,
    ],
    [
      "useCandidateList",
      () => api.useCandidateList({ state: "open" }),
      `GET ${G}/candidates?state=open&limit=50`,
    ],
    ["useCandidate", () => api.useCandidate("c"), `GET ${G}/candidates/c`],
    [
      "useGlossaryPolicy",
      () => meaning.useGlossaryPolicy("f"),
      "GET /api/v1/validation/folders/f/glossary-policy",
    ],
    ["useTermUsage", () => meaning.useTermUsage("t"), `GET ${G}/terms/t/usage`],
    [
      "useProposalImpact",
      () => meaning.useProposalImpact("v", true),
      `GET ${G}/proposals/v/impact`,
    ],
    [
      "useVersionMeanings",
      () => meaning.useVersionMeanings("c", "1.0.0"),
      "GET /api/v1/contracts/contracts/c/versions/1.0.0/meanings",
    ],
    [
      "useContractGlossaryUpdates",
      () => meaning.useContractGlossaryUpdates("c", true),
      "GET /api/v1/contracts/contracts/c/glossary-updates",
    ],
    [
      "useHomeGlossaryUpdates",
      () => meaning.useHomeGlossaryUpdates(true),
      "GET /api/v1/contracts/glossary-updates",
    ],
  ];

  it.each(queries)("%s reports an error", async (_name, hook, request) => {
    const seen = noBodies();
    const { result } = run(hook as () => { error: Error | null });
    await waitFor(() => {
      expect(result.current.error?.message).toMatch(/had no body/);
    });
    expect(seen[0]).toContain(request);
  });

  type Mutation = { mutateAsync: (input: never) => Promise<unknown> };
  const file = new Blob(["x"]);
  const upload = {
    folderId: "f",
    file,
    mediaType: "text/csv",
    dryRun: true,
  };
  const mutations: [string, () => unknown, unknown, string][] = [
    [
      "useProposeTerm",
      api.useProposeTerm,
      { folderId: "f", body: {} },
      `POST ${G}/folders/f/terms`,
    ],
    [
      "useProposeChange",
      () => api.useProposeChange("t"),
      {},
      `POST ${G}/terms/t/proposals`,
    ],
    [
      "useApproveProposal",
      () => api.useApproveProposal("v"),
      {},
      `POST ${G}/proposals/v/approve`,
    ],
    [
      "useRejectProposal",
      () => api.useRejectProposal("v"),
      "no",
      `POST ${G}/proposals/v/reject`,
    ],
    [
      "useConfirmTerm",
      () => api.useConfirmTerm("t"),
      undefined,
      `POST ${G}/terms/t/confirm`,
    ],
    [
      "useWithdrawProposal",
      api.useWithdrawProposal,
      "v",
      `POST ${G}/proposals/v/withdraw`,
    ],
    [
      "useDeprecateTerm",
      () => api.useDeprecateTerm("t"),
      undefined,
      `POST ${G}/terms/t/deprecate`,
    ],
    [
      "useImportTerms",
      api.useImportTerms,
      upload,
      `POST ${G}/folders/f/imports?dry_run=true`,
    ],
    [
      "useAddAbbreviation",
      () => api.useAddAbbreviation("o"),
      {},
      `POST ${G}/organizations/o/abbreviations`,
    ],
    [
      "useCandidateSourceUpload",
      api.useCandidateSourceUpload,
      upload,
      `POST ${G}/folders/f/candidate-sources?dry_run=true`,
    ],
    [
      "useUpdateCandidateMeaning",
      () => api.useUpdateCandidateMeaning("c"),
      {},
      `PATCH ${G}/candidates/c`,
    ],
    [
      "useMergeCandidate",
      () => api.useMergeCandidate("c"),
      "d",
      `POST ${G}/candidates/c/merge`,
    ],
    [
      "useDismissCandidate",
      () => api.useDismissCandidate("c"),
      "why",
      `POST ${G}/candidates/c/dismiss`,
    ],
    [
      "usePromoteCandidate",
      () => api.usePromoteCandidate("c"),
      {},
      `POST ${G}/candidates/c/promote`,
    ],
    [
      "useSetGlossaryPolicy",
      () => meaning.useSetGlossaryPolicy("f"),
      "off",
      "PUT /api/v1/validation/folders/f/glossary-policy",
    ],
  ];

  it.each(mutations)("%s rejects", async (_name, hook, input, request) => {
    const seen = noBodies();
    const { result } = run(hook as () => Mutation);
    await act(async () => {
      await expect(result.current.mutateAsync(input as never)).rejects.toThrow(
        /had no body/,
      );
    });
    expect(seen).toEqual([request]);
  });

  it("leaves out a related term whose answer has no body", async () => {
    noBodies();
    const { result } = run(() => api.useTermNames(["t"]));
    await waitFor(() => {
      expect(result.current).toEqual(new Map());
    });
  });

  it("suggests nothing", async () => {
    const seen = noBodies();
    const { result } = run(api.useTermSuggestionFetcher);
    await expect(result.current("ab")).resolves.toEqual([]);
    expect(seen).toHaveLength(2);
  });
});

describe("keyset lists", () => {
  type List = { hasMore: boolean; loadMore: () => void; rows: unknown[] };
  const lists: [string, () => List][] = [
    ["terms", () => api.useTermList({})],
    ["versions", () => api.useTermVersions("t")],
    ["history", () => api.useTermHistory("t", true)],
    ["review queue", () => api.useReviewQueue()],
    ["my proposals", () => api.useMyProposals()],
    ["overdue", () => api.useOverdue()],
    ["abbreviations", () => api.useAbbreviations("o", "cu")],
    [
      "candidates",
      () =>
        api.useCandidateList({
          state: "open",
          q: "cu",
          partitionFolderId: "o",
        }),
    ],
    ["usage", () => meaning.useTermUsage("t")],
    ["home updates", () => meaning.useHomeGlossaryUpdates(true)],
  ];

  it.each(lists)(
    "asks the next page of %s by its cursor",
    async (name, hook) => {
      const seen: URLSearchParams[] = [];
      server.use(
        http.get("*/api/v1/*", ({ request }) => {
          const query = new URL(request.url).searchParams;
          seen.push(query);
          return HttpResponse.json({
            items: [{ id: String(seen.length) }],
            next_cursor: query.has("cursor") ? null : "c2",
          });
        }),
      );
      const { result } = run(hook);
      await waitFor(() => {
        expect(result.current.hasMore).toBe(true);
      });
      act(() => {
        result.current.loadMore();
      });
      await waitFor(() => {
        expect(result.current.rows).toHaveLength(2);
      });
      expect(seen[0]?.has("cursor")).toBe(false);
      expect(seen[1]?.get("cursor")).toBe("c2");
      if (name === "abbreviations") {
        expect(seen[1]?.get("organization_id")).toBe("o");
        expect(seen[1]?.get("q")).toBe("cu");
      }
      if (name === "candidates")
        expect(seen[1]?.get("partition_folder_id")).toBe("o");
    },
  );

  it("suggests each term once, approved before proposed", async () => {
    server.use(
      http.get("*/api/v1/glossary/terms", ({ request }) =>
        HttpResponse.json({
          items: new URL(request.url).searchParams.has("state")
            ? [{ id: "a" }, { id: "b" }]
            : [{ id: "a" }],
          next_cursor: null,
        }),
      ),
    );
    const { result } = run(api.useTermSuggestionFetcher);
    await expect(result.current("ab")).resolves.toEqual([
      { id: "a" },
      { id: "b" },
    ]);
  });

  it("asks nothing for a version without a reference or without matches", () => {
    const seen = noBodies();
    run(() => api.useTermVersion("t", null));
    run(() => api.useTermMatches(null));
    run(() => api.useChangeCheck("t", null));
    expect(seen).toEqual([]);
  });
});

describe("dismissing a decision notice", () => {
  const notices = {
    items: [{ version_id: "a" }, { version_id: "b" }],
    next_cursor: null,
  };

  it("puts the row back when the dismissal is refused", async () => {
    let release: () => void = () => undefined;
    let reads = 0;
    server.use(
      // Only the first read answers: the refetch after the refusal stays pending, so the rows
      // can come back only from the restored cache.
      http.get("*/api/v1/glossary/notices", async () => {
        reads += 1;
        if (reads > 1) await new Promise<never>(() => undefined);
        return HttpResponse.json(notices);
      }),
      http.post("*/api/v1/glossary/notices/:id/dismiss", async () => {
        await new Promise<void>((done) => {
          release = done;
        });
        return new HttpResponse(null, { status: 500 });
      }),
    );
    const { result } = run(() => ({
      list: api.useNotices(true),
      dismiss: api.useDismissNotice(),
    }));
    await waitFor(() => {
      expect(result.current.list.data?.items).toHaveLength(2);
    });
    act(() => {
      result.current.dismiss.mutate("a");
    });
    await waitFor(() => {
      expect(result.current.list.data?.items).toEqual([{ version_id: "b" }]);
    });
    release();
    await waitFor(() => {
      expect(result.current.list.data?.items).toHaveLength(2);
    });
    expect(reads).toBe(2);
  });

  it("sends the dismissal even when no list was loaded", async () => {
    const seen = noBodies();
    const { result, queryClient } = run(api.useDismissNotice);
    await act(() => result.current.mutateAsync("a"));
    expect(seen).toEqual([`POST ${G}/notices/a/dismiss`]);
    expect(queryClient.getQueryData(api.glossaryKeys.notices)).toBeUndefined();
  });
});
