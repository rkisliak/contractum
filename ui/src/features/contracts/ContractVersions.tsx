// Versions tab (D-UI-10-01, D-UI-10-16, D-UI-10-17): every version, highest SemVer first, with
// status badges (text plus icon), publisher and time, size, media type and ODCS apiVersion, and a
// row actions menu. After a publish the page shows "Published 1.3.0 as Preview" (a warning that
// names the document's ODCS status when it was not `active`). A short "How to fetch" panel
// explains the URLs and links to the API docs.
import { WhenBy } from "@/components/DataTable/WhenBy";
import { Link } from "@tanstack/react-router";
import { History } from "lucide-react";
import { useState } from "react";
import type { ContractSummary, ContractVersion } from "@/api/types";
import { Alert } from "@/components/Alert";
import { Card } from "@/components/Card";
import { DataTable, type Column } from "@/components/DataTable";
import { ProblemAlert } from "@/components/ProblemAlert";
import { EmptyState, Skeleton } from "@/components/states";
import { TextLink } from "@/components/TextLink";
import { useCapabilities } from "@/features/access/useCapabilities";
import { formatDateTime } from "@/features/folders/FolderOverview";
import { problemOf } from "@/lib/unexpected";
import { absoluteUrl, useContract, useContractVersions } from "./api";
import { VersionActions } from "./VersionActions";
import { VersionBadges } from "./versionStatus";
import { publishedStatusCopy } from "./copy";
import styles from "./Contracts.module.css";
import { PrincipalName } from "@/components/PrincipalName";

/**
 * The allow-list of the `documentStatus` search param: the published document's ODCS status when
 * it was not `active` ("none": it set no status, "other": any value outside the ODCS list).
 */
export const PUBLISHED_DOCUMENT_STATUSES = [
  "proposed",
  "draft",
  "deprecated",
  "retired",
  "none",
  "other",
] as const;
export type PublishedDocumentStatus =
  (typeof PUBLISHED_DOCUMENT_STATUSES)[number];

export function isPublishedDocumentStatus(
  value: unknown,
): value is PublishedDocumentStatus {
  return (PUBLISHED_DOCUMENT_STATUSES as readonly unknown[]).includes(value);
}

/**
 * The `documentStatus` search param for a publish of a document with this ODCS status
 * (`documentStatus(saved)`): nothing when it is `active` or unknown.
 */
export function publishedDocumentStatus(status: string | null | undefined): {
  documentStatus?: PublishedDocumentStatus;
} {
  if (status === undefined || status === "active") return {};
  if (status === null) return { documentStatus: "none" };
  return {
    documentStatus: isPublishedDocumentStatus(status) ? status : "other",
  };
}

export type VersionsSearch = {
  published?: string;
  status?: string;
  warnings?: number;
  documentStatus?: PublishedDocumentStatus;
};

function sizeLabel(bytes: number): string {
  return bytes < 1024
    ? `${String(bytes)} B`
    : `${(bytes / 1024).toFixed(1)} KiB`;
}

function versionColumns({
  contractId,
  contract,
  latest,
  canPublish,
  onNotice,
}: {
  contractId: string;
  contract: ContractSummary | undefined;
  latest: string | null;
  canPublish: boolean;
  onNotice: (message: string) => void;
}): Column<ContractVersion>[] {
  return [
    {
      id: "semver",
      header: "Version",
      rowHeader: true,
      cell: (row) => (
        <Link
          to="/contracts/$contractId/versions/$ref"
          params={{ contractId, ref: row.semver }}
          className={styles.rowLink}
        >
          <span className={styles.ident}>{row.semver}</span>
        </Link>
      ),
    },
    {
      id: "status",
      header: "Status",
      cell: (row) => (
        <span className={styles.badges}>
          <VersionBadges version={row} />
        </span>
      ),
    },
    {
      id: "published",
      header: "Published",
      cell: (row) =>
        row.published_at ? (
          <WhenBy
            when={formatDateTime(row.published_at)}
            by={<PrincipalName id={row.published_by} />}
          />
        ) : (
          "Not recorded"
        ),
    },
    {
      id: "size",
      header: "Size",
      align: "end",
      cell: (row) => sizeLabel(row.size_bytes),
    },
    {
      id: "media",
      header: "Format",
      cell: (row) => (row.media_type.includes("json") ? "JSON" : "YAML"),
    },
    { id: "api", header: "ODCS", cell: (row) => row.odcs_api_version },
    {
      id: "actions",
      header: "Actions",
      cell: (row) =>
        contract ? (
          <VersionActions
            contract={contract}
            version={row}
            latest={latest}
            canPublish={canPublish}
            onNotice={onNotice}
          />
        ) : null,
    },
  ];
}

const PUBLISHED_AS: Record<string, string> = {
  latest: "Latest",
  preview: "Preview",
};

/** "Published 1.3.0 as Preview" after a publish, with a warning about the ODCS status. */
function PublishedAlert({
  search,
  documentStatus,
}: Readonly<{
  search: VersionsSearch;
  documentStatus: PublishedDocumentStatus | undefined;
}>) {
  if (!search.published) return null;
  const as = PUBLISHED_AS[search.status ?? ""] ?? "a new version";
  const says = documentStatus
    ? `. ${publishedStatusCopy.says(documentStatus)}`
    : "";
  return (
    <Alert
      intent={documentStatus ? "warning" : "success"}
      title={`Published ${search.published} as ${as}${says}`}
    >
      {search.status === "preview"
        ? "It is above the Latest, so consumers reach it by its own version number. Promote it to make it the Latest."
        : "Consumers fetching the Latest now receive it."}
      {documentStatus ? ` ${publishedStatusCopy.fix}` : null}
    </Alert>
  );
}

function VersionList({
  contractId,
  versions,
  columns,
}: Readonly<{
  contractId: string;
  versions: ReturnType<typeof useContractVersions>;
  columns: Column<ContractVersion>[];
}>) {
  if (versions.error)
    return (
      <ProblemAlert
        problem={problemOf(versions.error)}
        onRetry={() => void versions.refetch()}
      />
    );
  if (versions.data === undefined)
    return <Skeleton label="versions" rows={3} />;
  if (versions.data.length === 0)
    return (
      <EmptyState
        icon={History}
        heading="No published versions"
        body="Publish a draft to create the first version. It becomes the Latest."
        action={
          <Link
            to="/contracts/$contractId/drafts"
            params={{ contractId }}
            className={styles.rowLink}
          >
            Open drafts
          </Link>
        }
      />
    );
  return (
    <DataTable
      caption="Versions"
      captionHidden
      columns={columns}
      rows={versions.data}
      getRowId={(row) => row.version_id}
    />
  );
}

export function ContractVersions({
  contractId,
  search,
}: Readonly<{
  contractId: string;
  search: VersionsSearch;
}>) {
  const contract = useContract(contractId);
  const caps = useCapabilities(contract.data?.folder_id ?? null);
  const versions = useContractVersions(contractId);
  const [notice, setNotice] = useState<string | null>(null);
  const latest = versions.data?.find(
    (version) =>
      version.status === "latest" && version.lifecycle === "published",
  );
  const canPublish = caps.can("contract:publish");
  // Checked again here: the router hands down raw search keys of the parent routes as well.
  const documentStatus = isPublishedDocumentStatus(search.documentStatus)
    ? search.documentStatus
    : undefined;

  const columns = versionColumns({
    contractId,
    contract: contract.data,
    latest: latest?.semver ?? null,
    canPublish,
    onNotice: setNotice,
  });

  return (
    <section className={styles.stack} aria-label="Versions">
      <PublishedAlert search={search} documentStatus={documentStatus} />
      <output className={styles.status}>{notice}</output>
      <VersionList
        contractId={contractId}
        versions={versions}
        columns={columns}
      />
      <Card title="How to fetch">
        <div className={styles.stackTight}>
          <p className={styles.muted}>
            The Latest is always at{" "}
            <code className={styles.mono}>
              {absoluteUrl(
                `/api/v1/contracts/contracts/${contractId}/versions/latest`,
              )}
            </code>
            . Any version, a Preview included, is at its own number, for example{" "}
            <code className={styles.mono}>
              …/versions/{latest?.semver ?? "1.0.0"}
            </code>
            . Send a bearer token and{" "}
            <code className={styles.mono}>Accept: application/yaml</code> or{" "}
            <code className={styles.mono}>application/json</code>.
          </p>
          <TextLink href="/api/v1/docs" external>
            API documentation
          </TextLink>
        </div>
      </Card>
    </section>
  );
}
