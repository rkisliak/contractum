import { createFileRoute } from "@tanstack/react-router";
import { OverduePage } from "@/features/glossary/OverduePage";

// /glossary/overdue: terms the caller owns or approves whose review date has passed (the "Review
// overdue" tab).
export const Route = createFileRoute("/_app/glossary/overdue")({
  component: OverduePage,
});
