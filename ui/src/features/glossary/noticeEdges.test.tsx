// The glossary update notice and card show nothing when no bound term moved on.
import { render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { describe, expect, it, vi } from "vitest";
import { createApiClient } from "@/api/client";
import { http, HttpResponse, server } from "@/test/msw";
import { testConfig } from "@/test/renderApp";
import {
  GlossaryUpdatesCard,
  GlossaryUpdatesNotice,
} from "./GlossaryUpdatesNotice";

const client = createApiClient(testConfig);
vi.mock("@tanstack/react-router", async (original) => ({
  ...(await original<typeof import("@tanstack/react-router")>()),
  useRouteContext: () => ({ api: client }),
}));
vi.mock("@/features/access/useCapabilities", () => ({
  useCapabilities: () => ({ isPending: false, can: () => true }),
}));

describe("nothing moved on", () => {
  it("renders no notice on the contract page", async () => {
    let asked = 0;
    server.use(
      http.get("*/api/v1/contracts/contracts/c/glossary-updates", () => {
        asked += 1;
        return HttpResponse.json({ updates: [] });
      }),
    );
    const queryClient = new QueryClient();
    const { container } = render(
      <QueryClientProvider client={queryClient}>
        <GlossaryUpdatesNotice contractId="c" folderId="f" />
      </QueryClientProvider>,
    );
    await waitFor(() => {
      expect(queryClient.isFetching()).toBe(0);
      expect(asked).toBe(1);
    });
    expect(container).toBeEmptyDOMElement();
  });

  it("renders no card on Home", () => {
    render(<GlossaryUpdatesCard list={{ rows: [], error: null } as never} />);
    expect(screen.queryByText("Glossary updates")).toBeNull();
  });
});
