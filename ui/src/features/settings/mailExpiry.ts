// When the Entra client-secret expiry notice applies. One rule for the Mail tab and the admin
// area: a stored setup saved here (not managed by Helm, not the Mailpit override) that carries a
// recorded expiry date. The level itself always comes from the server.
import type { MailState } from "@/api/types";

export function mailExpiryApplies(mail: MailState): boolean {
  return (
    mail.source === "admin" &&
    !mail.managed_by_helm &&
    !mail.mailpit_evaluation &&
    mail.secret_expiry !== null
  );
}
