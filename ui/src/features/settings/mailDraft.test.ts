// The pure rules of the Mail tab: reading stored values, the fields a secret is bound to, the
// presets, the required values and the request body.
import { describe, expect, it } from "vitest";
import {
  applyPreset,
  BLANK_DRAFT,
  buildBody,
  destinationChanged,
  draftOf,
  missingFields,
  portValid,
  presetOf,
  sameDraft,
  storedProvider,
  tooLong,
  type MailDraft,
} from "./mailDraft";

const smtpDraft: MailDraft = {
  ...BLANK_DRAFT,
  host: "smtp.example.test",
  port: "587",
  username: "mailer",
};
const graphDraft: MailDraft = {
  ...BLANK_DRAFT,
  method: "graph",
  tenantId: "11111111-2222-4333-8444-555555555555",
  clientId: "7c1e5d2a-4b8f-4a36-9e0d-3f2a6b1c8d54",
  mailbox: "noreply@example.test",
  expiry: "2027-01-10",
};

describe("reading stored values", () => {
  it("starts from the blank draft when nothing is stored", () => {
    expect(draftOf({})).toEqual(BLANK_DRAFT);
    expect(storedProvider({})).toBeNull();
    expect(storedProvider({ provider: "other" })).toBeNull();
  });

  it("reads both targets and the provider", () => {
    const draft = draftOf({
      provider: "graph",
      smtp: { host: "h", port: 465, tls: "implicit", username: "u" },
      graph: {
        tenant_id: "t",
        client_id: "c",
        mailbox: "m@example.test",
        secret_expires_at: "2027-01-10",
      },
    });
    expect(draft).toEqual({
      method: "graph",
      host: "h",
      port: "465",
      tls: "implicit",
      username: "u",
      tenantId: "t",
      clientId: "c",
      mailbox: "m@example.test",
      expiry: "2027-01-10",
    });
    expect(storedProvider({ provider: "smtp" })).toBe("smtp");
  });

  it("ignores values of the wrong shape", () => {
    expect(draftOf({ smtp: "x", graph: 3 })).toEqual(BLANK_DRAFT);
    expect(sameDraft(BLANK_DRAFT, { ...BLANK_DRAFT })).toBe(true);
    expect(sameDraft(BLANK_DRAFT, { ...BLANK_DRAFT, host: "x" })).toBe(false);
  });
});

describe("presets", () => {
  it("fills only host, port and encryption", () => {
    const filled = applyPreset({ ...smtpDraft, tls: "implicit" }, "gmail");
    expect(filled).toMatchObject({
      host: "smtp.gmail.com",
      port: "587",
      tls: "starttls",
      username: "mailer",
    });
    expect(presetOf(filled)).toBe("gmail");
  });

  it("leaves the draft alone for Custom server and names it for a custom host", () => {
    expect(applyPreset(smtpDraft, "custom")).toBe(smtpDraft);
    expect(presetOf(smtpDraft)).toBe("custom");
    expect(presetOf(applyPreset(smtpDraft, "microsoft-365"))).toBe(
      "microsoft-365",
    );
  });
});

describe("what a stored secret is bound to", () => {
  it("does not flag an unchanged destination or a changed expiry", () => {
    expect(destinationChanged(smtpDraft, smtpDraft, "smtp")).toBe(false);
    expect(
      destinationChanged(
        { ...graphDraft, expiry: "2028-01-01" },
        graphDraft,
        "graph",
      ),
    ).toBe(false);
  });

  it.each([
    ["host", { host: "other.example.test" }],
    ["port", { port: "465" }],
    ["encryption", { tls: "implicit" as const }],
    ["username", { username: "other" }],
  ])("flags a changed SMTP %s", (_name, change) => {
    expect(
      destinationChanged({ ...smtpDraft, ...change }, smtpDraft, "smtp"),
    ).toBe(true);
  });

  it.each([
    ["tenant", { tenantId: "x" }],
    ["client", { clientId: "x" }],
    ["mailbox", { mailbox: "x@example.test" }],
  ])("flags a changed Graph %s", (_name, change) => {
    expect(
      destinationChanged({ ...graphDraft, ...change }, graphDraft, "graph"),
    ).toBe(true);
  });

  it("flags another provider and a first setup", () => {
    expect(destinationChanged(smtpDraft, graphDraft, "graph")).toBe(true);
    expect(destinationChanged(smtpDraft, BLANK_DRAFT, null)).toBe(true);
  });
});

describe("required values and sizes", () => {
  it("names the missing SMTP and Graph values", () => {
    expect(missingFields(BLANK_DRAFT, "need", "bad port")).toEqual({
      host: "need",
      username: "need",
    });
    expect(
      missingFields(
        { ...BLANK_DRAFT, host: "h", username: "u", port: "x" },
        "need",
        "bad port",
      ),
    ).toEqual({ port: "bad port" });
    expect(
      missingFields({ ...BLANK_DRAFT, method: "graph" }, "need", "bad port"),
    ).toEqual({ tenantId: "need", clientId: "need", mailbox: "need" });
    expect(missingFields(graphDraft, "need", "bad port")).toEqual({});
  });

  it("accepts ports 1 to 65535 only", () => {
    expect(["1", "587", "65535", " 25 "].every(portValid)).toBe(true);
    expect(["", "0", "65536", "-1", "1.5", "abc"].some(portValid)).toBe(false);
  });

  it("counts UTF-8 bytes, not characters", () => {
    expect(tooLong("a".repeat(256))).toBe(false);
    expect(tooLong("a".repeat(257))).toBe(true);
    expect(tooLong("é".repeat(129))).toBe(true);
  });
});

describe("the save body", () => {
  it("sends the chosen target, the typed secret and the password", () => {
    expect(buildBody(smtpDraft, "s3cret", "pw")).toEqual({
      values: {
        provider: "smtp",
        smtp: {
          host: "smtp.example.test",
          port: 587,
          tls: "starttls",
          username: "mailer",
        },
        graph: null,
      },
      secrets: { smtp_password: "s3cret" },
      current_password: "pw",
    });
  });

  it("leaves out an empty secret and an empty password", () => {
    const body = buildBody(graphDraft, "", "");
    expect(body.secrets).toEqual({});
    expect(body).not.toHaveProperty("current_password");
    expect(body.values.graph).toMatchObject({
      secret_expires_at: "2027-01-10",
    });
    expect(
      buildBody({ ...graphDraft, expiry: "" }, "", "").values.graph,
    ).toMatchObject({
      secret_expires_at: null,
    });
  });

  it("keeps the other method's target only when it is complete", () => {
    const both = {
      ...smtpDraft,
      ...{
        tenantId: graphDraft.tenantId,
        clientId: graphDraft.clientId,
        mailbox: graphDraft.mailbox,
      },
    };
    expect(buildBody(both, "", "").values.graph).not.toBeNull();
    expect(buildBody({ ...both, mailbox: "" }, "", "").values.graph).toBeNull();
    expect(buildBody(graphDraft, "", "").values.smtp).toBeNull();
    expect(
      buildBody({ ...graphDraft, host: "h", username: "u" }, "", "").values
        .smtp,
    ).not.toBeNull();
  });

  it("sends the re-authentication grant only when given, never with a password", () => {
    expect(buildBody(smtpDraft, "s", "", "grant-1")).toMatchObject({
      step_up_grant: "grant-1",
    });
    expect(buildBody(smtpDraft, "s", "", "grant-1")).not.toHaveProperty(
      "current_password",
    );
    expect(buildBody(smtpDraft, "s", "pw")).not.toHaveProperty("step_up_grant");
    expect(buildBody(smtpDraft, "s", "pw", "")).not.toHaveProperty(
      "step_up_grant",
    );
  });
});
