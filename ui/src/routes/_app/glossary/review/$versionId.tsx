import { createFileRoute } from "@tanstack/react-router";
import { ReviewPage } from "@/features/glossary/ReviewPage";

// /glossary/review/$versionId: one proposal with its changes, similar terms and decisions.
export const Route = createFileRoute("/_app/glossary/review/$versionId")({
  component: function ReviewRoute() {
    const { versionId } = Route.useParams();
    return <ReviewPage versionId={versionId} />;
  },
});
