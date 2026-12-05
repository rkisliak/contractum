// The ODCS column a glossary term stands for. `termToOdcsProperty` is the one mapping from a term
// to an ODCS schema property: the term page and the term form preview it, and the contract field
// picker inserts it. It is pure data (no markup), so the YAML preview is plain text in a `pre`.
//
// Both ODCS versions get the column name, the logical type and its format, the meaning, the
// classification level, the examples and the stable glossary link. Allowed values are an `enum`
// on 3.2.0 and an `invalidValues` quality check on 3.1.0 (3.1.0 has no `enum`); synonyms exist
// only on 3.2.0. ODCS has no unit field for a property, so the unit is a custom property. The
// physical type and name belong to the contract author, and the PII flag stays in the glossary.
import { Document, isMap, isScalar, isSeq } from "yaml";

export const ODCS_API_VERSIONS = ["v3.1.0", "v3.2.0"] as const;
export type OdcsApiVersion = (typeof ODCS_API_VERSIONS)[number];
export const DEFAULT_ODCS_API_VERSION: OdcsApiVersion = "v3.2.0";

/** The comment on the column name: the term suggests a name, the contract author decides it. */
export const ODCS_COLUMN_COMMENT = "# the contract author names the column";

/** The id in the glossary link before a term is saved (the server assigns it on submit). */
export const UNSAVED_TERM_ID = "<assigned on submit>";

/** The vendor of Contractum's own custom properties (ODCS 3.2.0 `customProperties[].vendor`). */
export const ODCS_VENDOR = "contractum";

/** The term fields the mapping reads: a term version, or the term form while someone types. */
export type OdcsTermSource = {
  /** Absent for a term that is not saved yet: the link then shows `UNSAVED_TERM_ID`. */
  term_id?: string | null;
  /** The major version the link names; absent for a new term, whose first version is 1. */
  major?: number | null;
  name: string;
  meaning: string;
  logical_type: string;
  format?: string | null;
  classification: string;
  examples?: readonly string[];
  allowed_values?: readonly string[];
  synonyms?: readonly string[];
  unit?: string | null;
};

export type OdcsCustomProperty = {
  property: string;
  value: string;
  vendor?: string;
};

export type OdcsQualityCheck = {
  metric: "invalidValues";
  arguments: { validValues: string[] };
  mustBe: 0;
};

export type OdcsAuthoritativeDefinition = {
  type: "glossary";
  url: string;
  description: string;
};

export type OdcsProperty = {
  name: string;
  /** This, the meaning and the classification are left out while the term form is empty. */
  logicalType?: string;
  logicalTypeOptions?: { format: string };
  description?: string;
  classification?: string;
  examples?: string[];
  enum?: { value: string }[];
  synonyms?: { synonym: string }[];
  quality?: OdcsQualityCheck[];
  customProperties?: OdcsCustomProperty[];
  authoritativeDefinitions?: OdcsAuthoritativeDefinition[];
};

// The logical types whose ODCS `logicalTypeOptions` define `format` (both versions).
const TYPES_WITH_FORMAT = new Set([
  "string",
  "date",
  "timestamp",
  "time",
  "integer",
  "number",
]);

/**
 * The suggested column name for a term name: snake_case ASCII ("Customer ID" -> "customer_id",
 * "customerId" -> "customer_id"). A name that starts with a digit gets a leading underscore; a
 * name with no letter or digit becomes "column".
 */
export function snakeCaseColumnName(name: string): string {
  const words = name
    .normalize("NFKD")
    .replace(/\p{M}/gu, "")
    // Split camelCase and acronym runs: "customerId" -> "customer Id", "HTTPServer" -> "HTTP Server".
    .replace(/([a-z])([A-Z])/g, "$1 $2")
    .replace(/([A-Z])([A-Z][a-z])/g, "$1 $2")
    .toLowerCase()
    .split(/[^a-z0-9]+/)
    .filter((word) => word !== "");
  if (words.length === 0) return "column";
  const column = words.join("_");
  return /^\d/.test(column) ? `_${column}` : column;
}

function present(values: readonly string[] | undefined): string[] {
  return (values ?? []).filter((value) => value !== "");
}

function filled(value: string | null | undefined): value is string {
  return value !== null && value !== undefined && value.trim() !== "";
}

function defaultOrigin(): string {
  return typeof window === "undefined" ? "" : window.location.origin;
}

/** v3.2.0 lists the allowed values as `enum`; v3.1.0 checks them with a quality rule. */
function addAllowedValues(
  property: OdcsProperty,
  allowed: string[],
  apiVersion: OdcsApiVersion,
): void {
  if (apiVersion === "v3.2.0")
    property.enum = allowed.map((value) => ({ value }));
  else
    property.quality = [
      {
        metric: "invalidValues",
        arguments: { validValues: allowed },
        mustBe: 0,
      },
    ];
}

/**
 * The ODCS schema property a term inserts, for one ODCS version. Keys follow the order a reader
 * expects (name, type, meaning, governance, values, links), and a key whose term field is empty is
 * left out. `origin` makes the glossary link absolute (default: the page's origin).
 */
export function termToOdcsProperty(
  term: OdcsTermSource,
  apiVersion: OdcsApiVersion,
  { origin = defaultOrigin() }: { origin?: string } = {},
): OdcsProperty {
  const v32 = apiVersion === "v3.2.0";
  const examples = present(term.examples);
  const allowed = present(term.allowed_values);
  const synonyms = present(term.synonyms);
  const property: OdcsProperty = { name: snakeCaseColumnName(term.name) };
  if (filled(term.logical_type)) property.logicalType = term.logical_type;
  if (filled(term.meaning)) property.description = term.meaning;
  if (filled(term.classification))
    property.classification = term.classification;
  if (filled(term.format) && TYPES_WITH_FORMAT.has(term.logical_type))
    property.logicalTypeOptions = { format: term.format };
  if (examples.length > 0) property.examples = examples;
  if (allowed.length > 0) addAllowedValues(property, allowed, apiVersion);
  if (v32 && synonyms.length > 0)
    property.synonyms = synonyms.map((synonym) => ({ synonym }));
  if (filled(term.unit))
    property.customProperties = [
      v32
        ? { property: "unit", value: term.unit, vendor: ODCS_VENDOR }
        : { property: "unit", value: term.unit },
    ];
  // The stable address a contract keeps: the newest approved minor of this major.
  const termId = filled(term.term_id)
    ? encodeURIComponent(term.term_id)
    : UNSAVED_TERM_ID;
  const major = typeof term.major === "number" ? term.major : 1;
  property.authoritativeDefinitions = [
    {
      type: "glossary",
      url: `${origin}/api/v1/glossary/terms/${termId}/versions/${String(major)}`,
      description: term.name,
    },
  ];
  // Rebuild in the documented key order (the optional keys were added as they apply).
  return orderKeys(property);
}

const KEY_ORDER: (keyof OdcsProperty)[] = [
  "name",
  "logicalType",
  "logicalTypeOptions",
  "description",
  "classification",
  "examples",
  "enum",
  "synonyms",
  "quality",
  "customProperties",
  "authoritativeDefinitions",
];

function orderKeys(property: OdcsProperty): OdcsProperty {
  const ordered: Record<string, unknown> = {};
  for (const key of KEY_ORDER)
    if (property[key] !== undefined) ordered[key] = property[key];
  return ordered as OdcsProperty;
}

/**
 * The preview text: the property as one item of a schema's `properties` list, ready to paste, with
 * the column-name comment on the `name` line. The YAML library quotes every value that needs it.
 */
export function odcsPropertyYaml(property: OdcsProperty): string {
  const doc = new Document([property]);
  const item = isSeq(doc.contents) ? doc.contents.items[0] : undefined;
  const name = isMap(item) ? item.items[0]?.value : undefined;
  if (isScalar(name)) name.comment = ODCS_COLUMN_COMMENT.slice(1);
  return doc.toString({ lineWidth: 0 });
}
