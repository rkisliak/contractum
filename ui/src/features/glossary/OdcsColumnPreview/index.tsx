// OdcsColumnPreview: the ODCS property a term inserts, as read-only YAML in a plain `pre` (no
// editor), for ODCS 3.2.0 by default or 3.1.0. The YAML is built from data by
// `termToOdcsProperty` and rendered as text, so a meaning or an example can never become markup.
// "Copy YAML" copies exactly what is shown. The term form feeds it the values being typed.
import { useState, type CSSProperties } from "react";
import { CopyButton } from "@/components/CopyButton";
import { SegmentedControl } from "@/components/SegmentedControl";
import { glossaryCopy } from "../copy";
import {
  DEFAULT_ODCS_API_VERSION,
  odcsPropertyYaml,
  termToOdcsProperty,
  type OdcsApiVersion,
  type OdcsTermSource,
} from "../odcs";
import styles from "./OdcsColumnPreview.module.css";

const OPTIONS: { value: OdcsApiVersion; label: string }[] = [
  { value: "v3.1.0", label: "ODCS 3.1.0" },
  { value: "v3.2.0", label: "ODCS 3.2.0" },
];

/**
 * The YAML as lines with their indentation apart: each line is a block that wraps with a hanging
 * indent, so a long meaning wraps on a phone without losing the structure. Selecting the text
 * still copies one line per block; "Copy YAML" copies the YAML itself.
 */
export function yamlLines(yaml: string): { indent: number; text: string }[] {
  return yaml
    .replace(/\n$/, "")
    .split("\n")
    .map((line) => {
      const text = line.trimStart();
      return { indent: line.length - text.length, text };
    });
}

export function OdcsColumnPreview({
  term,
  helper,
}: Readonly<{
  term: OdcsTermSource;
  /** A line under the YAML (the form explains when the column is inserted). */
  helper?: string;
}>) {
  const [apiVersion, setApiVersion] = useState<OdcsApiVersion>(
    DEFAULT_ODCS_API_VERSION,
  );
  const yaml = odcsPropertyYaml(termToOdcsProperty(term, apiVersion));
  const copy = glossaryCopy.overview;
  return (
    <div className={styles.preview}>
      <div className={styles.toolbar}>
        <SegmentedControl
          label={copy.odcsVersion}
          options={OPTIONS}
          value={apiVersion}
          onChange={setApiVersion}
        />
        <CopyButton
          value={yaml}
          label={copy.copyYaml}
          copiedLabel={copy.yamlCopied}
        />
      </div>
      <pre className={styles.yaml}>
        <code className={styles.code}>
          {yamlLines(yaml).map((line, index) => (
            <span
              key={`${String(index)}-${line.text}`}
              className={styles.line}
              style={{ "--indent": String(line.indent) } as CSSProperties}
            >
              {line.text}
            </span>
          ))}
        </code>
      </pre>
      {helper ? <p className={styles.helper}>{helper}</p> : null}
    </div>
  );
}
