// The Entra client-secret expiry notice in the admin area (Mail setup through Microsoft Graph).
// Shown above the page on every /admin route to holders of `settings:read` only; nobody else makes
// a settings request. The level is the server's (`secret_expiry.level`): this component never reads
// the browser clock. A person can dismiss the 30-day warning for the browser session (the key holds
// the expiry date, so a replaced secret with a new date shows again); the 7-day, 1-day and expired
// levels stay. The Mail tab shows the same notice itself, so it is not repeated there.
import { useRouterState } from "@tanstack/react-router";
import { useState } from "react";
import { TextLink } from "@/components/TextLink";
import { useCanReadSettings, useSettings } from "@/features/settings/api";
import { mailCopy } from "@/features/settings/mailCopy";
import { mailExpiryApplies } from "@/features/settings/mailExpiry";
import { MailExpiryNotice } from "@/features/settings/MailExpiryNotice";

const DISMISS_PREFIX = "dc-mail-expiry-dismissed:";
const MAIL_TAB = "/admin/settings?tab=mail";

function isDismissed(date: string): boolean {
  try {
    return window.sessionStorage.getItem(DISMISS_PREFIX + date) === "1";
  } catch {
    return false;
  }
}

function remember(date: string): void {
  try {
    window.sessionStorage.setItem(DISMISS_PREFIX + date, "1");
  } catch {
    // Storage blocked: the notice just comes back on the next page load.
  }
}

/** True for /admin and everything below it (not a sibling such as /administrators). */
function inAdminArea(pathname: string): boolean {
  return pathname === "/admin" || pathname.startsWith("/admin/");
}

function Notice() {
  const settings = useSettings();
  const onMailTab = useRouterState({
    select: (state) =>
      state.location.pathname.replace(/\/$/, "") === "/admin/settings" &&
      (state.location.search as { tab?: unknown }).tab === "mail",
  });
  const [dismissed, setDismissed] = useState<string | null>(null);
  const mail = settings.data?.sections.find(
    (section) => section.section === "mail",
  )?.mail;
  if (onMailTab || mail === null || mail === undefined) return null;
  if (!mailExpiryApplies(mail)) return null;
  const expiry = mail.secret_expiry;
  if (expiry === null) return null;
  if (expiry.level === "warning") {
    if (dismissed === expiry.expires_on || isDismissed(expiry.expires_on))
      return null;
  }
  return (
    <MailExpiryNotice
      expiry={expiry}
      action={<TextLink to={MAIL_TAB}>{mailCopy.expiry.replaceLink}</TextLink>}
      onDismiss={() => {
        remember(expiry.expires_on);
        setDismissed(expiry.expires_on);
      }}
    />
  );
}

export function MailExpiryBanner() {
  const pathname = useRouterState({
    select: (state) => state.location.pathname,
  });
  const canRead = useCanReadSettings();
  // The settings request lives in the inner component, so it exists only inside the admin area.
  return canRead && inAdminArea(pathname) ? <Notice /> : null;
}
