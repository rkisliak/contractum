// The wait wording of a rate-limit answer, shared by the test-email dialogs: "later" when the
// problem carries no usable `retry_after_s`, otherwise seconds or about N minutes.
import type { Problem } from "@/api/problem";

export function waitText(problem: Problem): string {
  const wait =
    problem.kind === "problem" ? problem.extensions?.retry_after_s : undefined;
  if (typeof wait !== "number" || wait < 1) return "later";
  return wait >= 120
    ? `in about ${String(Math.ceil(wait / 60))} minutes`
    : `in ${String(Math.ceil(wait))} seconds`;
}
