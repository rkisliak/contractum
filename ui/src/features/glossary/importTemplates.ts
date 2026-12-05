// The file side of "Import terms": the CSV and JSON templates generated in the browser, the media
// type a chosen file is sent with, and the term names of the file read back by row number. The API
// parses and checks every file itself; the names here only fill the "Term name" column of the
// check result, because a row problem from the server never repeats a value from the file.

/** The import columns, in the API's order (contracts `glossary/importer.py` IMPORT_COLUMNS). */
export const IMPORT_COLUMNS = [
  "name",
  "meaning",
  "synonyms",
  "examples",
  "logical_type",
  "format",
  "allowed_values",
  "unit",
  "classification",
  "pii",
  "owner",
  "related_terms",
] as const;

export type ImportMediaType = "text/csv" | "application/json";

/** List cells of a CSV file separate their values with this. */
const LIST_SEPARATOR = "|";

/** The owner written when the caller's own name cannot be used. */
const OWNER_PLACEHOLDER = "your.username";

/** A spreadsheet runs a cell that starts with one of these as a formula. */
const FORMULA_START = /^[=+\-@]/;

/** The example term both templates hold. No value starts with a formula character. */
const EXAMPLE = {
  name: "Delivery weight",
  meaning:
    "The weight of one parcel when it leaves the warehouse, packaging included.",
  synonyms: ["Parcel weight", "Shipping weight"],
  examples: ["2.5", "0.75"],
  logical_type: "number",
  format: "decimal(6,2)",
  allowed_values: [] as string[],
  unit: "kg",
  classification: "internal",
  pii: false,
  related_terms: [] as string[],
};

/**
 * The owner for the example row: the caller's own username or e-mail, so the template checks
 * clean as it is, unless it is empty, holds a line break or starts like a formula.
 */
function safeOwner(owner: string | null | undefined): string {
  const value = (owner ?? "").trim();
  return value === "" || FORMULA_START.test(value) || /[\r\n]/.test(value)
    ? OWNER_PLACEHOLDER
    : value;
}

function csvCell(value: string): string {
  return /[",\r\n]/.test(value) ? `"${value.replaceAll('"', '""')}"` : value;
}

/** A UTF-8 CSV with the header row and one example term. */
export function csvTemplate(owner?: string | null): string {
  const row: Record<(typeof IMPORT_COLUMNS)[number], string> = {
    name: EXAMPLE.name,
    meaning: EXAMPLE.meaning,
    synonyms: EXAMPLE.synonyms.join(LIST_SEPARATOR),
    examples: EXAMPLE.examples.join(LIST_SEPARATOR),
    logical_type: EXAMPLE.logical_type,
    format: EXAMPLE.format,
    allowed_values: EXAMPLE.allowed_values.join(LIST_SEPARATOR),
    unit: EXAMPLE.unit,
    classification: EXAMPLE.classification,
    pii: EXAMPLE.pii ? "yes" : "no",
    owner: safeOwner(owner),
    related_terms: EXAMPLE.related_terms.join(LIST_SEPARATOR),
  };
  const lines = [
    IMPORT_COLUMNS.join(","),
    IMPORT_COLUMNS.map((column) => csvCell(row[column])).join(","),
  ];
  return `${lines.join("\r\n")}\r\n`;
}

/** A JSON array with one example term: the same keys, lists as arrays, `pii` a boolean. */
export function jsonTemplate(owner?: string | null): string {
  const row = {
    name: EXAMPLE.name,
    meaning: EXAMPLE.meaning,
    synonyms: EXAMPLE.synonyms,
    examples: EXAMPLE.examples,
    logical_type: EXAMPLE.logical_type,
    format: EXAMPLE.format,
    allowed_values: EXAMPLE.allowed_values,
    unit: EXAMPLE.unit,
    classification: EXAMPLE.classification,
    pii: EXAMPLE.pii,
    owner: safeOwner(owner),
    related_terms: EXAMPLE.related_terms,
  };
  return `${JSON.stringify([row], null, 2)}\n`;
}

/** A `data:` link that downloads the text (an `<a download>` needs no script to save it). */
export function templateHref(text: string, mediaType: ImportMediaType): string {
  return `data:${mediaType};charset=utf-8,${encodeURIComponent(text)}`;
}

/** A `.json` file (or one the browser types as JSON) is sent as JSON, anything else as CSV. */
export function importMediaType(file: File): ImportMediaType {
  return file.name.toLowerCase().endsWith(".json") ||
    file.type === "application/json"
    ? "application/json"
    : "text/csv";
}

/** The rest of a quoted cell from `from` (after the opening quote): its text and where it ends. */
function quotedRun(text: string, from: number): [string, number] {
  let value = "";
  let i = from;
  while (i < text.length) {
    const char = text.charAt(i);
    if (char !== '"') {
      value += char;
      i += 1;
    } else if (text[i + 1] === '"') {
      value += '"';
      i += 2;
    } else return [value, i + 1];
  }
  return [value, i];
}

/**
 * The rows of a CSV text: comma separated, `"` quotes with `""` for a quote, CRLF, LF or CR line
 * ends, a line break kept inside quotes. Lenient: it never throws (the server judges the file).
 */
export function parseCsv(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = "";
  let i = 0;
  const endRow = () => {
    row.push(cell);
    rows.push(row);
    row = [];
    cell = "";
  };
  while (i < text.length) {
    const char = text[i] ?? "";
    if (char === '"') {
      const [value, end] = quotedRun(text, i + 1);
      cell += value;
      i = end;
      continue;
    }
    if (char === ",") {
      row.push(cell);
      cell = "";
    } else if (char === "\r" || char === "\n") {
      endRow();
      if (char === "\r" && text[i + 1] === "\n") i += 1;
    } else cell += char;
    i += 1;
  }
  if (cell !== "" || row.length > 0) endRow();
  return rows;
}

function csvNames(text: string): Map<number, string> {
  const names = new Map<number, string>();
  let nameAt: number | null = null;
  let row = 0;
  for (const cells of parseCsv(text)) {
    const stripped = cells.map((cell) => cell.trim());
    if (!stripped.some(Boolean)) continue;
    if (nameAt === null) {
      nameAt = stripped.findIndex((cell) => cell.toLowerCase() === "name");
      continue;
    }
    row += 1;
    const name = nameAt < 0 ? "" : (stripped[nameAt] ?? "");
    if (name !== "") names.set(row, name);
  }
  return names;
}

function jsonNames(text: string): Map<number, string> {
  const names = new Map<number, string>();
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    return names;
  }
  if (!Array.isArray(parsed)) return names;
  parsed.forEach((item: unknown, index) => {
    if (typeof item !== "object" || item === null) return;
    const name = (item as Record<string, unknown>).name;
    if (typeof name === "string" && name.trim() !== "")
      names.set(index + 1, name.trim());
  });
  return names;
}

/**
 * The term name of each row of the file the caller chose, numbered as the server numbers rows:
 * from 1 in file order, the CSV header and blank lines not counted. A row without a readable
 * name is left out.
 */
export function rowNames(
  bytes: ArrayBuffer | Uint8Array,
  mediaType: ImportMediaType,
): Map<number, string> {
  // The decoder drops a byte order mark, as the server does.
  const text = new TextDecoder("utf-8").decode(bytes);
  return mediaType === "application/json" ? jsonNames(text) : csvNames(text);
}
