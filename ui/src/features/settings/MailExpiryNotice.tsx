// The Entra client-secret expiry notice of the Mail tab and the admin area. The level comes from
// the server (`expiry.level`, counted on identity's UTC date); this component never reads the
// browser clock. Warning for 30 to 8 days, danger for 7 to 1 days and when expired, nothing else.
import type { ReactNode } from "react";
import type { MailExpiry } from "@/api/types";
import { Alert } from "@/components/Alert";
import { expiryTitle, mailCopy } from "./mailCopy";

// A date-only value has no time zone: format it as UTC so it never shifts a day.
const dateOnly = new Intl.DateTimeFormat(undefined, {
  dateStyle: "medium",
  timeZone: "UTC",
});

export function formatExpiryDate(expiresOn: string): string {
  const date = new Date(`${expiresOn}T00:00:00Z`);
  return Number.isNaN(date.getTime()) ? expiresOn : dateOnly.format(date);
}

export type MailExpiryNoticeProps = {
  expiry: MailExpiry | null | undefined;
  /** The "Replace client secret" link; its target depends on where the notice is mounted. */
  action?: ReactNode;
  /** Honoured at the 30-day (warning) level only: the 7-day, 1-day and expired levels stay. */
  onDismiss?: () => void;
};

export function MailExpiryNotice({
  expiry,
  action,
  onDismiss,
}: Readonly<MailExpiryNoticeProps>) {
  if (!expiry || expiry.level === "none") return null;
  const date = formatExpiryDate(expiry.expires_on);
  if (expiry.level === "expired") {
    return (
      <Alert
        intent="danger"
        title={expiryTitle(expiry.days_left)}
        action={action}
      >
        {mailCopy.expiry.expired}
      </Alert>
    );
  }
  if (expiry.level === "danger") {
    return (
      <Alert
        intent="danger"
        title={expiryTitle(expiry.days_left)}
        action={action}
      >
        {mailCopy.expiry.replaceNow(date)}
      </Alert>
    );
  }
  return (
    <Alert
      intent="warning"
      title={expiryTitle(expiry.days_left)}
      action={action}
      onDismiss={onDismiss}
    >
      {mailCopy.expiry.replaceBefore(date)}
    </Alert>
  );
}
