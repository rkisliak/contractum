// The demo dataset the journeys read (journey-helpers.ts `findDemo`), created through the API as
// admin when it is missing, so the UI e2e suite also runs on a cold stack (`CI_FULL=1
// scripts/ci.sh` wipes the volumes first). Every step looks before it creates, so a second run on
// the same stack changes nothing:
//   Acme > Payments > Ledger and Fraud (folders)
//   Ledger: contract "Orders" (urn:acme:ledger:orders) 1.0.0 and 1.1.0 published, a 1.2.0 draft
//   Acme: rule set acme-baseline (three rules as in the hand-made demo, version 1 published,
//         mandatory, so it warns first), the published template "Acme batch table", the
//         approved glossary term "Customer ID" (synonym "Client"; version 1.1 adds
//         "Customer number") and the approved term "Order total" with a breaking change waiting
//         for review (the unit EUR), which the review queue and review page show, and the
//         Acme abbreviation "rmt" for "remittance" on the Abbreviations tab
//   Glossary terms besides those at Acme above, all approved: "Country code" and "Currency
//         code" company-wide at ROOT, "Merchant ID" and "Payment method" at Acme, "Booking date"
//         at Ledger, and "Chargeback rate" at Fraud, which a Ledger member never sees (a sibling
//         Team's term)
//   Fraud: card demo-analytics-team pinned to Orders 1.0.0, and the contract "Disputes"
//         (urn:acme:fraud:disputes) held as a 1.0.0 draft only, whose column customer_id matches
//         the term "Customer ID" unbound, so validating it gives a glossary binding finding
//   Acme glossary candidates: a candidate source upload of two tables that both hold
//         settlement_reference and payout_batch_number, which the detector turns into two open
//         candidates (one to decide on, one to merge into)
//   Identities: local user demo-alice in the Acme group acme-data-engineers, the Acme service
//   account acme-pipeline, and the fake directory's Entra user Alice and service principal
//   Demo pipeline registered at ROOT (the Data Eng group is registered by global-setup.ts)
import type { APIRequestContext } from "@playwright/test";
import { Client, type Page_ } from "./seed-client";

type Folder = { id: string; path: string; kind: string };
type Draft = { id: string; etag: string };

const ORDERS_ODCS_ID = "urn:acme:ledger:orders";

function ordersYaml(version: string): string {
  return `kind: DataContract
id: ${ORDERS_ODCS_ID}
apiVersion: v3.2.0
name: Orders
version: "${version}"
status: active
domain: payments
description:
  purpose: Orders booked by the Ledger team, one row per order.
schema:
  - name: orders
    physicalType: table
    description: Booked orders.
    properties:
      - name: order_id
        logicalType: string
        description: Unique order identifier.
      - name: amount
        logicalType: number
        description: Order total.
`;
}

const TEMPLATE_YAML = `kind: DataContract
id: urn:acme:template:batch-table
apiVersion: v3.2.0
name: Acme batch table
version: "1.0.0"
status: draft
description:
  purpose: Starting point for a daily batch table at Acme.
schema:
  - name: table_name
    physicalType: table
    properties:
      - name: id
        logicalType: string
`;

const BASELINE_RULES = [
  {
    key: "require-description",
    description: "Every contract explains its purpose.",
    target: "$",
    condition: "has(this.description)",
    severity: "error",
    message: "Add a description to the contract.",
    fixtures: {
      pass: [{ document: { description: { purpose: "x" } } }],
      fail: [{ document: { name: "no description" } }],
    },
  },
  {
    key: "owner-email-format",
    description: "Support channels are mail or web links.",
    target: "$",
    condition:
      '!has(this.support) || this.support.all(s, !has(s.url) || s.url.startsWith("mailto:") || s.url.startsWith("https://"))',
    severity: "warning",
    message: "Use a mailto: or https:// link for support.",
    fixtures: {
      pass: [{ document: { support: [{ url: "mailto:team@example.com" }] } }],
      fail: [{ document: { support: [{ url: "ftp://example.com" }] } }],
    },
  },
  {
    key: "domain-set",
    description: "A contract names its business domain.",
    target: "$",
    condition: "has(this.domain)",
    severity: "info",
    message: "Set the domain of the contract.",
    fixtures: {
      pass: [{ document: { domain: "payments" } }],
      fail: [{ document: { name: "no domain" } }],
    },
  },
];

async function ensureFolders(api: Client): Promise<Record<string, Folder>> {
  const wanted: [path: string, parent: string | null, name: string][] = [
    ["acme", null, "Acme"],
    ["acme/payments", "acme", "Payments"],
    ["acme/payments/ledger", "acme/payments", "Ledger"],
    ["acme/payments/fraud", "acme/payments", "Fraud"],
  ];
  const folders = await api.all<Folder>("identity/folders");
  const root = folders.find((f) => f.kind === "root");
  if (!root) throw new Error("demo seed: no ROOT folder");
  const byPath: Record<string, Folder> = { "": root };
  for (const [path, parent, name] of wanted) {
    const found = folders.find((f) => f.path === path);
    if (found) {
      byPath[path] = found;
      continue;
    }
    const parentId = parent === null ? root.id : byPath[parent]?.id;
    if (!parentId) throw new Error(`demo seed: no parent for ${path}`);
    const created = await api.post("identity/folders", {
      json: {
        parent_id: parentId,
        slug: path.split("/").at(-1),
        display_name: name,
      },
    });
    byPath[path] = { ...(created.body as Folder), path };
  }
  return byPath;
}

async function publishDraft(
  api: Client,
  contractId: string,
  draft: Draft,
): Promise<void> {
  await api.post(
    `contracts/contracts/${contractId}/drafts/${draft.id}/publish`,
    {
      headers: { "If-Match": draft.etag },
    },
  );
}

async function ensureOrders(api: Client, ledgerId: string): Promise<string> {
  const listed = await api.get<Page_<{ id: string }>>(
    `contracts/contracts?folder_id=${ledgerId}&odcs_id=${ORDERS_ODCS_ID}`,
  );
  const existing = listed.items[0];
  if (existing) return existing.id;
  const created = (
    await api.post(`contracts/folders/${ledgerId}/contracts`, {
      yaml: ordersYaml("1.0.0"),
    })
  ).body as { contract: { id: string }; draft: Draft };
  const contractId = created.contract.id;
  await publishDraft(api, contractId, created.draft);
  const next = async (from: string) =>
    (
      (
        await api.post(`contracts/contracts/${contractId}/drafts`, {
          json: { from_version: from, bump: "minor" },
        })
      ).body as { draft: Draft }
    ).draft;
  await publishDraft(api, contractId, await next("1.0.0"));
  await next("1.1.0"); // left as the 1.2.0 draft the editor screens open
  return contractId;
}

async function ensureRuleSet(api: Client, acmeId: string): Promise<void> {
  const sets = await api.all<{ name: string }>(
    `validation/folders/${acmeId}/rule-sets`,
  );
  if (sets.some((s) => s.name === "acme-baseline")) return;
  const created = await api.post(`validation/folders/${acmeId}/rule-sets`, {
    json: { name: "acme-baseline" },
  });
  const { id } = created.body as { id: string };
  const saved = await api.put(`validation/rule-sets/${id}/draft`, {
    json: { description: "Acme baseline rules", rules: BASELINE_RULES },
    headers: { "If-Match": created.etag },
  });
  await api.post(`validation/rule-sets/${id}/publish`, {
    headers: { "If-Match": saved.etag },
  });
  await api.put(`validation/rule-sets/${id}/mandatory`, {
    json: { mandatory: true },
  });
}

async function ensureTemplate(api: Client, acmeId: string): Promise<void> {
  const templates = await api.all<{ name: string }>(
    `contracts/templates?folder_id=${acmeId}`,
  );
  if (templates.some((t) => t.name === "Acme batch table")) return;
  const created = await api.post(
    `contracts/folders/${acmeId}/templates?name=${encodeURIComponent("Acme batch table")}`,
    { yaml: TEMPLATE_YAML },
  );
  const { template } = created.body as { template: { id: string } };
  await api.post(`contracts/templates/${template.id}/publish`);
}

export const DEMO_TERM = "Customer ID";

type TermRow = { id: string; name: string; state: string };

/** The approved glossary term "Customer ID" at Acme, owned by the admin who seeds it. A Global
 * admin may approve their own proposal (the approval is flagged), so one account is enough. The
 * term gets a second, minor version (1.1 adds a synonym), so its Versions tab can compare two. */
async function ensureTerm(api: Client, acmeId: string): Promise<void> {
  const terms = await api.all<TermRow>(
    `glossary/terms?folder_id=${acmeId}&state=any`,
  );
  const found = terms.find((t) => t.name === DEMO_TERM);
  let termId = found?.id;
  if (found?.state !== "approved") {
    let proposalId: string | undefined;
    if (found) {
      // A run stopped between propose and approve: approve the waiting proposal.
      const term = await api.get<{ proposal: { id: string } | null }>(
        `glossary/terms/${found.id}`,
      );
      proposalId = term.proposal?.id;
    } else {
      const me = await api.get<{ principal_id: string }>("identity/me");
      const created = await api.post(`glossary/folders/${acmeId}/terms`, {
        json: {
          ...DEMO_TERM_CONTENT,
          owner: { type: "user", id: me.principal_id },
        },
      });
      const body = created.body as { id: string; proposal: { id: string } };
      termId = body.id;
      proposalId = body.proposal.id;
    }
    if (proposalId === undefined)
      throw new Error(`demo seed: term ${DEMO_TERM} is ${found?.state ?? "?"}`);
    await api.post(`glossary/proposals/${proposalId}/approve`, { json: {} });
  }
  if (termId === undefined) throw new Error("demo seed: no term id");
  await ensureTermChange(api, termId);
}

const DEMO_TERM_CONTENT = {
  name: DEMO_TERM,
  meaning:
    "The number that identifies one customer across every system of the company.",
  synonyms: ["Client"],
  examples: ["C-000123"],
  logical_type: "string",
  format: "C-NNNNNN",
  classification: "internal",
  pii: true,
} as const;

type TermDetail = {
  current_version: {
    version: string;
    owner: { type: string; id: string };
  } | null;
  proposal: { id: string; state: string } | null;
};

/** Version 1.1 of the demo term: the synonym "Customer number" added (a minor change). */
async function ensureTermChange(api: Client, termId: string): Promise<void> {
  const term = await api.get<TermDetail>(`glossary/terms/${termId}`);
  const current = term.current_version;
  if (current === null || current.version !== "1.0") return;
  let proposalId =
    term.proposal?.state === "proposed" ? term.proposal.id : undefined;
  if (proposalId === undefined) {
    const changed = await api.post(`glossary/terms/${termId}/proposals`, {
      json: {
        ...DEMO_TERM_CONTENT,
        synonyms: ["Client", "Customer number"],
        owner: current.owner,
      },
    });
    proposalId = (changed.body as { proposal: { id: string } }).proposal.id;
  }
  await api.post(`glossary/proposals/${proposalId}/approve`, { json: {} });
}

export const DEMO_REVIEW_TERM = "Order total";

const ORDER_TOTAL_CONTENT = {
  name: DEMO_REVIEW_TERM,
  meaning: "The amount a customer pays for one order, taxes included.",
  synonyms: ["Order amount"],
  examples: ["120.50"],
  logical_type: "number",
  classification: "internal",
  pii: false,
} as const;

type ReviewTermDetail = {
  current_version: {
    unit: string | null;
    owner: { type: string; id: string };
  } | null;
  pending_proposal: { version_id: string } | null;
};

/**
 * The approved term "Order total" at Acme with one change waiting for review, so the review queue
 * and the review page have a proposal on every run. The change sets the unit EUR (breaking); if a
 * run approved it, the next proposal takes the unit away again, so a change always waits.
 */
async function ensureReviewProposal(
  api: Client,
  acmeId: string,
): Promise<void> {
  const terms = await api.all<TermRow>(
    `glossary/terms?folder_id=${acmeId}&state=any`,
  );
  const found = terms.find((t) => t.name === DEMO_REVIEW_TERM);
  let termId = found?.id;
  if (found?.state !== "approved") {
    let proposalId: string | undefined;
    if (found) {
      const term = await api.get<{ proposal: { id: string } | null }>(
        `glossary/terms/${found.id}`,
      );
      proposalId = term.proposal?.id;
    } else {
      const me = await api.get<{ principal_id: string }>("identity/me");
      const created = await api.post(`glossary/folders/${acmeId}/terms`, {
        json: {
          ...ORDER_TOTAL_CONTENT,
          owner: { type: "user", id: me.principal_id },
        },
      });
      const body = created.body as { id: string; proposal: { id: string } };
      termId = body.id;
      proposalId = body.proposal.id;
    }
    if (proposalId === undefined)
      throw new Error(
        `demo seed: term ${DEMO_REVIEW_TERM} is ${found?.state ?? "?"}`,
      );
    await api.post(`glossary/proposals/${proposalId}/approve`, { json: {} });
  }
  if (termId === undefined) throw new Error("demo seed: no review term id");
  const term = await api.get<ReviewTermDetail>(`glossary/terms/${termId}`);
  const current = term.current_version;
  if (current === null || term.pending_proposal) return;
  await api.post(`glossary/terms/${termId}/proposals`, {
    json: {
      ...ORDER_TOTAL_CONTENT,
      ...(current.unit === "EUR" ? {} : { unit: "EUR" }),
      owner: current.owner,
    },
  });
}

/** The company-wide term every signed-in reader sees (scope "Company-wide"). */
export const DEMO_ROOT_TERM = "Country code";

const COUNTRY_CODE_CONTENT = {
  name: DEMO_ROOT_TERM,
  meaning:
    "The country a record belongs to, as a two-letter ISO 3166-1 alpha-2 code.",
  synonyms: ["Country"],
  examples: ["DE"],
  logical_type: "string",
  format: "ISO 3166-1 alpha-2",
  classification: "public",
  pii: false,
} as const;

/** More of the demo vocabulary, so the Terms list reads like a real glossary. */
const MORE_DEMO_TERMS = {
  root: [
    {
      name: "Currency code",
      meaning:
        "The currency of an amount, as a three-letter ISO 4217 code such as EUR.",
      synonyms: ["Currency"],
      examples: ["EUR"],
      logical_type: "string",
      format: "ISO 4217",
      classification: "public",
      pii: false,
    },
  ],
  acme: [
    {
      name: "Merchant ID",
      meaning:
        "The number the acquirer gives one merchant, the same in every payment system.",
      synonyms: ["Merchant number"],
      examples: ["M-004211"],
      logical_type: "string",
      format: "M-NNNNNN",
      classification: "internal",
      pii: false,
    },
    {
      name: "Payment method",
      meaning:
        "How the customer paid for an order: card, bank transfer, wallet or invoice.",
      synonyms: ["Payment type"],
      examples: ["card"],
      logical_type: "string",
      classification: "internal",
      pii: false,
    },
  ],
  ledger: [
    {
      name: "Booking date",
      meaning:
        "The day an order was booked in the ledger, in the company's reporting time zone.",
      synonyms: ["Posting date"],
      examples: ["2026-11-30"],
      logical_type: "date",
      format: "yyyy-MM-dd",
      classification: "internal",
      pii: false,
    },
  ],
} as const;

/** The Fraud Team's own term: Ledger, its sibling, never sees it. */
export const DEMO_SIBLING_TERM = "Chargeback rate";

const CHARGEBACK_RATE_CONTENT = {
  name: DEMO_SIBLING_TERM,
  meaning:
    "The share of settled card payments that customers disputed within 120 days.",
  synonyms: ["Dispute rate"],
  examples: ["0.4"],
  logical_type: "number",
  unit: "percent",
  classification: "confidential",
  pii: false,
} as const;

/**
 * An approved term with one version in `folderId`, proposed and approved by the seeding admin (a
 * Global admin's own approval is allowed and flagged). A run stopped between the two steps is
 * finished by approving the waiting proposal.
 */
async function ensureApprovedTerm(
  api: Client,
  folderId: string,
  content: { name: string } & Record<string, unknown>,
): Promise<void> {
  const terms = await api.all<TermRow>(
    `glossary/terms?folder_id=${folderId}&state=any`,
  );
  const found = terms.find((t) => t.name === content.name);
  if (found?.state === "approved") return;
  let proposalId: string | undefined;
  if (found) {
    const term = await api.get<{ proposal: { id: string } | null }>(
      `glossary/terms/${found.id}`,
    );
    proposalId = term.proposal?.id;
  } else {
    const me = await api.get<{ principal_id: string }>("identity/me");
    const created = await api.post(`glossary/folders/${folderId}/terms`, {
      json: { ...content, owner: { type: "user", id: me.principal_id } },
    });
    proposalId = (created.body as { proposal: { id: string } }).proposal.id;
  }
  if (proposalId === undefined)
    throw new Error(
      `demo seed: term ${content.name} is ${found?.state ?? "?"}`,
    );
  await api.post(`glossary/proposals/${proposalId}/approve`, { json: {} });
}

/** Acme's own abbreviation, so the Abbreviations tab has an Organization row to remove. */
export const DEMO_ABBREVIATION = { abbr: "rmt", expansion: "remittance" };

async function ensureAbbreviation(api: Client, acmeId: string): Promise<void> {
  const rows = await api.all<{ abbr: string; organization_id: string | null }>(
    `glossary/abbreviations?organization_id=${acmeId}&q=${DEMO_ABBREVIATION.abbr}`,
  );
  if (
    rows.some(
      (row) =>
        row.abbr === DEMO_ABBREVIATION.abbr && row.organization_id === acmeId,
    )
  )
    return;
  await api.post(`glossary/organizations/${acmeId}/abbreviations`, {
    json: DEMO_ABBREVIATION,
  });
}

/** The columns of the demo candidate source; each becomes one open glossary candidate at Acme. */
export const DEMO_CANDIDATE_COLUMNS = [
  "settlement_reference",
  "payout_batch_number",
] as const;

// Each column in two uploaded tables: a candidate needs evidence from two distinct sources.
const CANDIDATE_SOURCE = [
  {
    table: "erp.settlements",
    column: "settlement_reference",
    type: "varchar(64)",
  },
  { table: "bank.payouts", column: "SettlementReference", type: "varchar(64)" },
  {
    table: "erp.settlements",
    column: "payout_batch_number",
    type: "varchar(32)",
  },
  { table: "bank.payouts", column: "PayoutBatchNumber", type: "varchar(32)" },
];

const CANDIDATE_WAIT_MS = 60_000;

const sleep = (ms: number) =>
  new Promise<void>((resolve) => setTimeout(resolve, ms));

/** The ids of the open candidates holding each demo column (undefined where none is open). */
async function openCandidates(
  api: Client,
  acmeId: string,
): Promise<(string | undefined)[]> {
  const ids: (string | undefined)[] = [];
  for (const column of DEMO_CANDIDATE_COLUMNS) {
    const page = await api.get<Page_<{ id: string }>>(
      `glossary/candidates?state=open&partition_folder_id=${acmeId}&q=${encodeURIComponent(column)}`,
    );
    ids.push(page.items[0]?.id);
  }
  return ids;
}

const twoOpen = (ids: (string | undefined)[]) =>
  ids.every((id) => id !== undefined) && new Set(ids).size === ids.length;

/**
 * Two open glossary candidates at Acme, for the candidate page and its decisions (Promote, Merge
 * into the other one, Dismiss). They come from a real candidate source upload by the admin (a
 * Global admin curates every folder); the upload wakes the detector, so this waits for its pass.
 * A newer upload replaces the same tables' columns, so uploading again changes nothing. A
 * candidate someone dismissed, merged or promoted stays closed, which this reports.
 */
async function ensureCandidates(api: Client, acmeId: string): Promise<void> {
  if (twoOpen(await openCandidates(api, acmeId))) return;
  await api.post(`glossary/folders/${acmeId}/candidate-sources?dry_run=false`, {
    json: CANDIDATE_SOURCE,
  });
  const deadline = Date.now() + CANDIDATE_WAIT_MS;
  while (Date.now() < deadline) {
    await sleep(1000);
    if (twoOpen(await openCandidates(api, acmeId))) return;
  }
  throw new Error(
    `demo seed: ${DEMO_CANDIDATE_COLUMNS.join(" and ")} are not two open glossary candidates at Acme (a dismissed, merged or promoted candidate stays closed)`,
  );
}

export const DISPUTES_ODCS_ID = "urn:acme:fraud:disputes";

// customer_id equals the key of the approved Acme term "Customer ID" and is not bound, so a
// validation of the draft gives glossary-binding-suggested (or -required under a binding switch).
const DISPUTES_YAML = `kind: DataContract
id: ${DISPUTES_ODCS_ID}
apiVersion: v3.2.0
name: Disputes
version: "1.0.0"
status: draft
domain: payments
description:
  purpose: Card payment disputes the Fraud team reviews, one row per dispute.
schema:
  - name: disputes
    physicalType: table
    description: Opened disputes.
    properties:
      - name: dispute_id
        logicalType: string
        description: Unique dispute identifier.
      - name: customer_id
        logicalType: string
        description: The customer who opened the dispute.
`;

/**
 * The Fraud contract "Disputes", only ever a draft: never published, so the candidate detector
 * (which reads Latest versions) never sees it, and its draft editor offers "Mark intentionally
 * not bound" once validated (a validation changes nothing).
 */
async function ensureDisputesDraft(
  api: Client,
  fraudId: string,
): Promise<void> {
  const listed = await api.get<Page_<{ id: string }>>(
    `contracts/contracts?folder_id=${fraudId}&odcs_id=${DISPUTES_ODCS_ID}`,
  );
  if (listed.items[0]) return;
  await api.post(`contracts/folders/${fraudId}/contracts`, {
    yaml: DISPUTES_YAML,
  });
}

async function ensureCard(
  api: Client,
  fraudId: string,
  ordersId: string,
): Promise<void> {
  const cards = await api.all<{ name: string }>(
    `contracts/folders/${fraudId}/cards`,
  );
  if (cards.some((c) => c.name === "demo-analytics-team")) return;
  const created = await api.post(`contracts/folders/${fraudId}/cards`, {
    json: {
      name: "demo-analytics-team",
      description: "Fraud analytics, reads the Ledger orders.",
      contacts: [
        {
          name: "Analytics on call",
          kind: "email",
          value: "analytics@example.com",
        },
        {
          name: "Fraud lead",
          kind: "email",
          value: "fraud-lead@example.com",
        },
      ],
      email_enabled: false,
    },
  });
  const card = created.body as { id: string };
  await api.post(`contracts/cards/${card.id}/subscriptions`, {
    json: { contract_id: ordersId, version: "1.0.0" },
  });
}

const ENTRA_ALICE = "a11ce000-0000-4000-8000-000000000001";
// "Demo pipeline" in infra/fake-graph/directory.json; the API e2e suite registers "Pipeline" itself
// and needs its 201, so the demo never takes that one.
const ENTRA_PIPELINE = "de30b1ce-0000-4000-8000-000000000005";

async function ensureIdentities(
  api: Client,
  rootId: string,
  acmeId: string,
): Promise<void> {
  const users = await api.all<{ id: string; username: string }>(
    "identity/users",
  );
  if (!users.some((u) => u.username === "demo-alice"))
    await api.post("identity/users", {
      json: {
        username: "demo-alice",
        password: "Demo-Alice-2026-pass!",
        display_name: "Alice Demo",
      },
    });
  const groups = await api.all<{ id: string; name: string }>("identity/groups");
  let group = groups.find((g) => g.name === "acme-data-engineers");
  if (!group) {
    group = (
      await api.post("identity/groups", {
        json: { name: "acme-data-engineers", owner_folder_id: acmeId },
      })
    ).body as { id: string; name: string };
    await api.post(`identity/groups/${group.id}/members`, {
      json: { username: "demo-alice" },
      allowConflict: true,
    });
  }
  const accounts = await api.all<{ name: string }>("identity/service-accounts");
  if (!accounts.some((a) => a.name === "acme-pipeline"))
    await api.post("identity/service-accounts", {
      json: { owner_folder_id: acmeId, name: "acme-pipeline" },
    });
  // An Entra user registration has no owner folder; a service principal is owned by ROOT.
  await api.post("identity/entra/users", {
    json: { object_id: ENTRA_ALICE },
    allowConflict: true,
  });
  await api.post("identity/entra/service-principals", {
    json: { owner_folder_id: rootId, object_id: ENTRA_PIPELINE },
    allowConflict: true,
  });
}

/** Creates whatever part of the demo dataset is missing; `token` is an admin access token. */
export async function ensureDemoData(
  ctx: APIRequestContext,
  token: string,
): Promise<void> {
  const api = new Client(ctx, token, "demo seed");
  const folders = await ensureFolders(api);
  const acme = folders["acme"];
  const ledger = folders["acme/payments/ledger"];
  const fraud = folders["acme/payments/fraud"];
  if (!acme || !ledger || !fraud) throw new Error("demo seed: folders missing");
  const root = folders[""];
  if (!root) throw new Error("demo seed: no ROOT folder");
  await ensureIdentities(api, root.id, acme.id);
  const ordersId = await ensureOrders(api, ledger.id);
  await ensureTemplate(api, acme.id);
  await ensureTerm(api, acme.id);
  await ensureReviewProposal(api, acme.id);
  await ensureAbbreviation(api, acme.id);
  await ensureApprovedTerm(api, root.id, COUNTRY_CODE_CONTENT);
  await ensureApprovedTerm(api, fraud.id, CHARGEBACK_RATE_CONTENT);
  for (const [folderId, terms] of [
    [root.id, MORE_DEMO_TERMS.root],
    [acme.id, MORE_DEMO_TERMS.acme],
    [ledger.id, MORE_DEMO_TERMS.ledger],
  ] as const)
    for (const content of terms)
      await ensureApprovedTerm(api, folderId, content);
  await ensureCard(api, fraud.id, ordersId);
  await ensureDisputesDraft(api, fraud.id);
  await ensureCandidates(api, acme.id);
  // Last: once mandatory, the set warns on every later publish under Acme.
  await ensureRuleSet(api, acme.id);
}
