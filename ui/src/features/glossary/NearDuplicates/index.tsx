// NearDuplicates: the similar terms under the term form's Name field, as a warning Alert titled
// "Similar terms already exist" with up to five rows. Each row names the term (a link that opens
// in a new tab, so the form keeps what was typed), its scope, its state and why it matches:
// "Same name in Acme", "Synonym of Customer" or "Similar name". The server returns only terms the
// caller may see. Blocking rows (an approved term with this name in the folder chain) are the
// Name field's error instead, so the caller passes the other rows; no rows render nothing. The
// review page's "Similar terms" card passes `bare`: the same rows without the Alert around them.
import type { GlossarySimilarItem } from "@/api/types";
import { Alert } from "@/components/Alert";
import { TextLink } from "@/components/TextLink";
import { cx } from "@/lib/cx";
import { glossaryCopy } from "../copy";
import { TermBadges } from "../TermBadges";
import { useScopeLabel } from "../TermOverview";
import styles from "./NearDuplicates.module.css";

const copy = glossaryCopy.form;

/** Why a similar term matches, in words. */
export function similarReason(
  item: GlossarySimilarItem,
  scope: string,
): string {
  switch (item.reason) {
    case "same_name":
      return copy.similarReason.same_name(scope);
    case "synonym_of":
      return copy.similarReason.synonym_of(item.name);
    default:
      return copy.similarReason.similar_to;
  }
}

export function NearDuplicates({
  items,
  bare = false,
}: Readonly<{
  items: readonly GlossarySimilarItem[];
  /** The rows alone, for a card that has its own title. */
  bare?: boolean;
}>) {
  const scopeOf = useScopeLabel();
  if (items.length === 0) return null;
  const rows = (
    <ul className={cx(styles.list, bare && styles.spaced)}>
      {items.slice(0, 5).map((item) => {
        const scope = scopeOf(item.folder_id);
        return (
          <li key={item.id} className={styles.row}>
            <span className={styles.name}>
              <TextLink
                href={`/glossary/terms/${encodeURIComponent(item.id)}`}
                external
              >
                {item.name}
              </TextLink>
            </span>
            <span className={styles.facts}>
              <span>{scope}</span>
              <TermBadges state={item.state} />
              <span>{similarReason(item, scope)}</span>
            </span>
          </li>
        );
      })}
    </ul>
  );
  if (bare) return rows;
  return (
    <Alert intent="warning" title={copy.similarTitle}>
      {rows}
    </Alert>
  );
}
