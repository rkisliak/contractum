// The term page Where used tab (IMPC-01): the published contracts the caller may read whose
// versions bind the term, each with its newest binding version and the bound columns, page by
// page ("Load more contracts"). The server trims every page to the caller's scope; the screen
// never prints a total or a count.
import { Link } from "@tanstack/react-router";
import { DataTable, type Column } from "@/components/DataTable";
import { ProblemAlert } from "@/components/ProblemAlert";
import { EmptyState, Skeleton } from "@/components/states";
import { problemOf } from "@/lib/unexpected";
import { useTermUsage, type TermUsageItem } from "./meaningApi";
import { meaningCopy } from "./meaningCopy";
import styles from "./TermPage.module.css";

const copy = meaningCopy.usage;

function Older({ item }: Readonly<{ item: TermUsageItem }>) {
  if (item.older.length === 0 && !item.more_versions) return null;
  return (
    <span className={styles.details}>
      {item.older.map((version) => (
        <Link
          key={version.version_id}
          to="/contracts/$contractId/versions/$ref"
          params={{ contractId: item.contract_id, ref: version.semver }}
          className={styles.link}
        >
          {version.semver}
        </Link>
      ))}
      {item.more_versions ? <span>{copy.moreVersions}</span> : null}
    </span>
  );
}

export function TermUsage({ termId }: Readonly<{ termId: string }>) {
  const usage = useTermUsage(termId);
  if (usage.error)
    return (
      <ProblemAlert problem={problemOf(usage.error)} onRetry={usage.refetch} />
    );
  if (usage.isPending) return <Skeleton label={copy.loading} rows={4} />;
  if (usage.rows.length === 0)
    return <EmptyState heading={copy.emptyHeading} body={copy.emptyBody} />;

  const columns: Column<TermUsageItem>[] = [
    {
      id: "contract",
      header: copy.contract,
      rowHeader: true,
      cell: (item) => (
        <Link
          to="/contracts/$contractId/versions/$ref"
          params={{ contractId: item.contract_id, ref: item.newest.semver }}
          className={styles.link}
        >
          {item.name ?? item.odcs_id}
        </Link>
      ),
    },
    {
      id: "version",
      header: copy.version,
      nowrap: true,
      cell: (item) => item.newest.semver,
    },
    {
      id: "columns",
      header: copy.columns,
      cell: (item) =>
        item.newest.columns
          .map((column) => copy.column(column.column, column.major))
          .join(", "),
    },
    {
      id: "older",
      header: copy.olderVersions,
      hideBelow: 768,
      cell: (item) => <Older item={item} />,
    },
  ];
  return (
    <DataTable
      caption={copy.caption}
      captionHidden
      columns={columns}
      rows={usage.rows}
      getRowId={(item) => item.contract_id}
      loadMore={{
        hasMore: usage.hasMore,
        isLoadingMore: usage.isLoadingMore,
        onLoadMore: usage.loadMore,
        error: usage.pageError,
        label: copy.loadMore,
        busyLabel: copy.loadingMore,
      }}
    />
  );
}
