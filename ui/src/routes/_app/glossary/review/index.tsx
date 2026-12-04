import { createFileRoute } from "@tanstack/react-router";
import { ReviewQueuePage } from "@/features/glossary/ReviewQueuePage";

// /glossary/review: the proposals the caller may decide, oldest first.
export const Route = createFileRoute("/_app/glossary/review/")({
  component: ReviewQueuePage,
});
