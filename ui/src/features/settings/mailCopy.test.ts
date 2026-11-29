// The mail copy module: the closed outcome table and its fallback, the presets and the helpers.
import { describe, expect, it } from "vitest";
import {
  expiryTitle,
  MAIL_OUTCOME_COPY,
  MAIL_PRESETS,
  MAILPIT_SWITCH_URL,
  MAIL_RUNBOOK_URL,
  mailCopy,
  outcomeCopy,
} from "./mailCopy";

describe("outcomeCopy", () => {
  it("is success only for accepted and warning for every other code", () => {
    expect(outcomeCopy("accepted")).toMatchObject({
      label: "Accepted by server",
      intent: "success",
    });
    for (const code of Object.keys(MAIL_OUTCOME_COPY)) {
      if (code !== "accepted") expect(outcomeCopy(code).intent).toBe("warning");
    }
  });

  it("gives every code a label and a text with no placeholder or server detail", () => {
    for (const [code, copy] of Object.entries(MAIL_OUTCOME_COPY)) {
      expect(copy.label.length, code).toBeGreaterThan(0);
      expect(copy.text.length, code).toBeGreaterThan(0);
      expect(copy.text, code).not.toMatch(/[{}]/);
    }
    expect(Object.keys(MAIL_OUTCOME_COPY)).toHaveLength(19);
  });

  it("reads a code outside the table, null and undefined as Failed", () => {
    for (const code of [
      "totally-new-code",
      "constructor",
      "",
      null,
      undefined,
    ]) {
      expect(outcomeCopy(code)).toEqual({
        label: "Failed",
        text: "The mail service could not send the message.",
        intent: "warning",
      });
    }
  });
});

describe("presets", () => {
  it("fills host, port and encryption for the two providers and nothing for Custom", () => {
    const byId = Object.fromEntries(MAIL_PRESETS.map((p) => [p.id, p]));
    expect(byId["custom"]?.values).toBeNull();
    expect(byId["custom"]?.hint).toBeNull();
    expect(byId["microsoft-365"]?.values).toEqual({
      host: "smtp.office365.com",
      port: 587,
      tls: "starttls",
    });
    expect(byId["microsoft-365"]?.hint).toContain("end of December 2026");
    expect(byId["gmail"]?.values).toEqual({
      host: "smtp.gmail.com",
      port: 587,
      tls: "starttls",
    });
    expect(byId["gmail"]?.hint).toContain("app password");
  });
});

describe("expiryTitle", () => {
  it("says days, 1 day and has expired", () => {
    expect(expiryTitle(30)).toBe("Entra client secret expires in 30 days");
    expect(expiryTitle(2)).toBe("Entra client secret expires in 2 days");
    expect(expiryTitle(1)).toBe("Entra client secret expires in 1 day");
    expect(expiryTitle(0)).toBe("Entra client secret has expired");
    expect(expiryTitle(-4)).toBe("Entra client secret has expired");
  });
});

describe("mailCopy helpers", () => {
  it("builds the dynamic strings", () => {
    expect(mailCopy.daysLeft(1)).toBe("1 day left");
    expect(mailCopy.daysLeft(12)).toBe("12 days left");
    expect(mailCopy.testDialog.sentTo("me@example.com")).toBe(
      "Sent to me@example.com",
    );
    expect(mailCopy.testDialog.rateLimited.text("in 30 seconds")).toBe(
      "Try again in 30 seconds.",
    );
    expect(mailCopy.expiry.replaceBefore("Dec 14, 2026")).toBe(
      "on Dec 14, 2026. Replace it before then.",
    );
    expect(mailCopy.expiry.replaceNow("Dec 14, 2026")).toBe(
      "on Dec 14, 2026. Replace it now.",
    );
  });

  it("points the runbook link at the Graph restriction section of the admin page", () => {
    expect(MAIL_RUNBOOK_URL).toBe(
      "https://rkisliak.github.io/contractum/admin/outgoing-mail/#restrict-graph-mailsend-to-one-mailbox",
    );
  });

  it("points the Mailpit link at the switch section of the admin page", () => {
    expect(MAILPIT_SWITCH_URL).toBe(
      "https://rkisliak.github.io/contractum/admin/outgoing-mail/#switch-from-mailpit-to-your-mail-server",
    );
  });
});
