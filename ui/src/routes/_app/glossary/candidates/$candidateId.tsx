import { createFileRoute } from "@tanstack/react-router";
import { CandidatePage } from "@/features/glossary/CandidatePage";

// /glossary/candidates/$candidateId: one candidate with the evidence the caller may read.
export const Route = createFileRoute("/_app/glossary/candidates/$candidateId")({
  component: function CandidateRoute() {
    const { candidateId } = Route.useParams();
    return <CandidatePage key={candidateId} candidateId={candidateId} />;
  },
});
