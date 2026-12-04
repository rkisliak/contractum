// Glossary records for the term page tests (Overview, Versions, History, TermDiff) and the draft
// editor's Glossary panel.
import type { components } from "@/api/schema.gen";
import type {
  GlossaryMyProposalItem,
  GlossaryNoticeItem,
  GlossaryOverdueItem,
  GlossaryTerm,
  GlossaryTermHistoryItem,
  GlossaryTermListItem,
  GlossaryTermVersion,
  GlossaryTermVersionListItem,
} from "@/api/types";

export function termVersionFixture(
  overrides: Partial<GlossaryTermVersion> = {},
): GlossaryTermVersion {
  return {
    id: "v-1",
    term_id: "term-1",
    term_state: "approved",
    version: "1.0",
    major: 1,
    minor: 0,
    state: "approved",
    name: "Customer ID",
    meaning: "The number that identifies one customer across systems.",
    synonyms: ["Client"],
    examples: ["C-000123"],
    logical_type: "string",
    format: "uuid",
    allowed_values: ["A", "B"],
    unit: "EUR",
    classification: "internal",
    pii: true,
    owner: { type: "user", id: "local:ada" },
    related_term_ids: [],
    change_type: "new",
    computed_change: "new",
    reason_codes: [],
    content_sha256: "abc",
    proposed_by: "local:ada",
    proposed_at: "2026-11-30T10:00:00Z",
    decided_by: "local:bob",
    decided_at: "2026-11-30T11:00:00Z",
    self_approved: false,
    classification_lowered: false,
    stable_url: "/api/v1/glossary/terms/term-1/versions/1",
    ...overrides,
  };
}

export function termVersionListItemFixture(
  overrides: Partial<GlossaryTermVersionListItem> = {},
): GlossaryTermVersionListItem {
  return { ...termVersionFixture(), decision_reason: null, ...overrides };
}

export function termFixture(
  overrides: Partial<GlossaryTerm> = {},
): GlossaryTerm {
  return {
    id: "term-1",
    folder_id: "acme-id",
    organization_id: "acme-id",
    name: "Customer ID",
    state: "approved",
    review_by: "2099-12-01",
    stable_url: "/api/v1/glossary/terms/term-1/versions/1",
    current_version: termVersionFixture(),
    proposal: null,
    related: [],
    pending_proposal: null,
    created_by: "local:ada",
    created_at: "2026-11-30T10:00:00Z",
    updated_by: "local:bob",
    updated_at: "2026-11-30T11:00:00Z",
    ...overrides,
  };
}

export function termHistoryFixture(
  overrides: Partial<GlossaryTermHistoryItem> = {},
): GlossaryTermHistoryItem {
  return {
    id: "h-1",
    occurred_at: "2026-11-30T11:00:00Z",
    action: "glossary_term.version_approved",
    actor: { type: "user", id: "local:bob" },
    version: "1.0",
    version_state: "approved",
    term_state: "approved",
    change_type: "new",
    classification: "internal",
    pii: true,
    self_approved: false,
    classification_lowered: false,
    changed_fields: [],
    replaced_by_term_id: null,
    review_by: "2027-11-30",
    ...overrides,
  };
}

export function myProposalFixture(
  overrides: Partial<GlossaryMyProposalItem> = {},
): GlossaryMyProposalItem {
  return {
    version_id: "p-1",
    term_id: "term-1",
    name: "Customer ID",
    version: "1.1",
    base_version: "1.0",
    computed_change: "minor",
    change_type: "minor",
    folder_id: "acme-id",
    state: "proposed",
    term_state: "approved",
    proposed_at: "2026-11-28T09:00:00Z",
    decided_by: null,
    decided_at: null,
    rejection_reason: null,
    withdrawable: true,
    ...overrides,
  };
}

export function overdueFixture(
  overrides: Partial<GlossaryOverdueItem> = {},
): GlossaryOverdueItem {
  return {
    term_id: "term-1",
    name: "Customer ID",
    folder_id: "acme-id",
    version: "1.0",
    owner: { type: "user", id: "local:ada" },
    review_by: "2026-11-28",
    days_overdue: 3,
    is_owner: true,
    last_confirmed_at: null,
    last_confirmed_by: null,
    ...overrides,
  };
}

export function noticeFixture(
  overrides: Partial<GlossaryNoticeItem> = {},
): GlossaryNoticeItem {
  return {
    version_id: "p-1",
    term_id: "term-1",
    name: "Customer ID",
    version: "1.1",
    folder_id: "acme-id",
    outcome: "approved",
    decided_by: "local:bob",
    decided_at: "2026-11-30T11:00:00Z",
    reason: null,
    ...overrides,
  };
}

export function termListItemFixture(
  overrides: Partial<GlossaryTermListItem> = {},
): GlossaryTermListItem {
  return {
    id: "term-1",
    folder_id: "acme-id",
    organization_id: "acme-id",
    name: "Customer ID",
    meaning_preview: "The number that identifies one customer across systems.",
    logical_type: "string",
    format: "uuid",
    classification: "internal",
    pii: true,
    state: "approved",
    overdue: false,
    review_by: "2099-12-01",
    matched: null,
    ...overrides,
  };
}

/** A new term that is not approved yet: no current version, its first version is the proposal. */
export function proposedTermFixture(
  overrides: Partial<GlossaryTerm> = {},
): GlossaryTerm {
  return termFixture({
    id: "term-2",
    name: "Order total",
    state: "proposed",
    stable_url: null,
    current_version: null,
    proposal: termVersionFixture({
      id: "v-2",
      term_id: "term-2",
      term_state: "proposed",
      state: "proposed",
      name: "Order total",
      meaning: "The amount the customer pays for one order.",
      logical_type: "number",
      format: null,
      allowed_values: [],
      unit: "EUR",
      synonyms: [],
      examples: [],
      decided_by: null,
      decided_at: null,
      stable_url: null,
    }),
    ...overrides,
  });
}

// ---------------------------------------------------------------------------------------------
// Bound meaning (Phase 22): the folder switch, Where used, the impact preview, meanings, updates.

type Schemas = components["schemas"];

export function policyLevelFixture(
  overrides: Partial<Schemas["GlossaryPolicyLevelOut"]> = {},
): Schemas["GlossaryPolicyLevelOut"] {
  return {
    active: false,
    enforce_at: null,
    enforced: false,
    grace_days: 0,
    source_folder_id: null,
    ...overrides,
  };
}

export function glossaryPolicyFixture(
  overrides: Partial<Schemas["GlossaryPolicyOut"]> = {},
): Schemas["GlossaryPolicyOut"] {
  return {
    folder_id: "ledger-id",
    own: null,
    effective: {
      mode: null,
      matching: policyLevelFixture(),
      every: policyLevelFixture(),
    },
    ...overrides,
  };
}

export function termUsageItemFixture(
  overrides: Partial<Schemas["GlossaryTermUsageItemOut"]> = {},
): Schemas["GlossaryTermUsageItemOut"] {
  return {
    contract_id: "contract-1",
    folder_id: "ledger-id",
    name: "Orders",
    odcs_id: "orders",
    more_versions: false,
    older: [],
    newest: {
      version_id: "version-1",
      semver: "1.2.0",
      columns: [
        {
          binding_pointer: "/schema/0/properties/0/authoritativeDefinitions/0",
          column: "customer_id",
          major: 1,
          pointer: "/schema/0/properties/0",
          resolved_version: "1.0",
        },
      ],
    },
    ...overrides,
  };
}

export function impactContractFixture(
  overrides: Partial<Schemas["GlossaryImpactContractOut"]> = {},
): Schemas["GlossaryImpactContractOut"] {
  return {
    contract_id: "contract-1",
    folder_id: "ledger-id",
    name: "Orders",
    odcs_id: "orders",
    semver: "1.2.0",
    version_id: "version-1",
    columns: [
      {
        column: "customer_id",
        key: null,
        major: 1,
        pointer: "/schema/0/properties/0",
      },
    ],
    ...overrides,
  };
}

export function meaningFixture(
  overrides: Partial<Schemas["ContractMeaningOut"]> = {},
): Schemas["ContractMeaningOut"] {
  return {
    available: true,
    binding_pointer: "/schema/0/properties/0/authoritativeDefinitions/0",
    classification: "internal",
    column: "customer_id",
    logical_type: "string",
    major: 1,
    meaning: "The customer who placed the order.",
    name: "Customer ID",
    pointer: "/schema/0/properties/0",
    recorded: true,
    state: "approved",
    term_id: "term-1",
    version: "1.0",
    ...overrides,
  };
}

export function glossaryUpdateFixture(
  overrides: Partial<Schemas["ContractGlossaryUpdateOut"]> = {},
): Schemas["ContractGlossaryUpdateOut"] {
  return {
    current_major: 2,
    name: "Customer ID",
    pinned_major: 1,
    state: "approved",
    term_id: "term-1",
    ...overrides,
  };
}
