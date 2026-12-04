import { createFileRoute } from "@tanstack/react-router";
import { MyProposalsPage } from "@/features/glossary/MyProposalsPage";

// /glossary/proposals: the caller's own proposals, newest first (the "My proposals" tab).
export const Route = createFileRoute("/_app/glossary/proposals")({
  component: MyProposalsPage,
});
