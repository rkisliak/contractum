import { createFileRoute, redirect } from "@tanstack/react-router";

// /glossary has no page of its own: it opens the terms list, a fixed internal route.
export const Route = createFileRoute("/_app/glossary/")({
  beforeLoad: () => {
    throw redirect({ to: "/glossary/terms", replace: true });
  },
});
