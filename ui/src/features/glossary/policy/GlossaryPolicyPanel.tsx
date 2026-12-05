// The folder Glossary tab (MAND-02): the mandatory glossary binding switch. Every reader of the
// folder's approved terms sees what applies here (each active level, its enforce date and the
// folder it comes from) and the folder's own setting. Holders of glossary:mandate at the folder
// also get the level choice; a level weaker than one set above is disabled with the reason. The
// capability only hides or disables: the API decides again, and a refusal (409
// glossary-policy-weaker, folder-archived) shows in a ProblemAlert.
import { useId, useState } from "react";
import type { Problem } from "@/api/problem";
import type { Folder } from "@/api/types";
import { Badge } from "@/components/Badge";
import { Button } from "@/components/Button";
import { Card } from "@/components/Card";
import { ProblemAlert } from "@/components/ProblemAlert";
import { useToast } from "@/components/Toast";
import { NotAvailable, Skeleton } from "@/components/states";
import { useCapabilities } from "@/features/access/useCapabilities";
import { useFolder } from "@/features/folders/api";
import { problemOf } from "@/lib/unexpected";
import { ChoiceFieldset } from "../ClassificationField";
import { formatDay } from "../copy";
import {
  useClearGlossaryPolicy,
  useGlossaryPolicy,
  useSetGlossaryPolicy,
  type GlossaryPolicy,
  type GlossaryPolicyLevel,
} from "../meaningApi";
import { meaningCopy, type PolicyChoice } from "../meaningCopy";
import styles from "./GlossaryPolicyPanel.module.css";

const copy = meaningCopy.policy;
const RANK: Record<PolicyChoice, number> = { off: 0, matching: 1, every: 2 };
const CHOICES: PolicyChoice[] = ["off", "matching", "every"];

/** The strongest level set on a folder above this one, and where (null when none). */
export function inheritedFloor(
  policy: GlossaryPolicy,
): { mode: PolicyChoice; sourceId: string } | null {
  const { every, matching } = policy.effective;
  const above = (level: GlossaryPolicyLevel) =>
    level.active &&
    level.source_folder_id !== null &&
    level.source_folder_id !== policy.folder_id;
  if (above(every) && every.source_folder_id)
    return { mode: "every", sourceId: every.source_folder_id };
  if (above(matching) && matching.source_folder_id)
    return { mode: "matching", sourceId: matching.source_folder_id };
  return null;
}

/** "Set at <folder>": this folder, or the named folder above it. */
function SourceFolder({ id, self }: Readonly<{ id: string; self: string }>) {
  const folder = useFolder(id);
  const name =
    id === self
      ? copy.thisFolder
      : (folder.data?.display_name ?? copy.folderAbove);
  return <span className={styles.source}>{copy.inheritedFrom(name)}</span>;
}

function LevelStatus({ level }: Readonly<{ level: GlossaryPolicyLevel }>) {
  if (level.enforced) return <Badge intent="danger">{copy.enforced}</Badge>;
  return (
    <Badge intent="warning">
      {level.enforce_at === null
        ? copy.enforced
        : copy.warnsUntil(formatDay(level.enforce_at))}
    </Badge>
  );
}

function LevelLine({
  mode,
  level,
  folderId,
}: Readonly<{
  mode: "matching" | "every";
  level: GlossaryPolicyLevel;
  folderId: string;
}>) {
  return (
    <span className={styles.level}>
      <span>{copy.level(mode)}</span>
      <LevelStatus level={level} />
      {level.source_folder_id !== null ? (
        <SourceFolder id={level.source_folder_id} self={folderId} />
      ) : null}
    </span>
  );
}

function LevelForm({
  policy,
  folderId,
}: Readonly<{
  policy: GlossaryPolicy;
  folderId: string;
}>) {
  const id = useId();
  const toast = useToast();
  const set = useSetGlossaryPolicy(folderId);
  const clear = useClearGlossaryPolicy(folderId);
  const current: PolicyChoice = policy.own?.mode ?? "off";
  const [choice, setChoice] = useState<PolicyChoice>(current);
  const [problem, setProblem] = useState<Problem | null>(null);
  const floor = inheritedFloor(policy);
  const floorFolder = useFolder(floor?.sourceId ?? folderId);
  const floorName = floorFolder.data?.display_name ?? copy.folderAbove;
  const busy = set.isPending || clear.isPending;

  function save() {
    setProblem(null);
    const done = {
      onSuccess: () => {
        toast({ title: copy.saved });
      },
      onError: (error: unknown) => {
        setProblem(problemOf(error));
      },
    };
    if (choice === "off") clear.mutate(undefined, done);
    else set.mutate(choice, done);
  }

  return (
    <form
      className={styles.form}
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        save();
      }}
    >
      {problem ? <ProblemAlert problem={problem} /> : null}
      <ChoiceFieldset
        id={`${id}-level`}
        legend={copy.legend}
        layout="levels"
        value={choice}
        onChange={(next) => {
          setChoice(CHOICES.find((value) => value === next) ?? "off");
        }}
        helper={floor ? copy.stricterOnly(floorName) : undefined}
        options={CHOICES.map((value) => ({
          value,
          label: copy.level(value),
          meaning: copy.levelMeaning[value],
          disabled: floor !== null && RANK[value] < RANK[floor.mode],
        }))}
      />
      <Button
        type="submit"
        variant="primary"
        size="small"
        disabled={choice === current}
        busy={busy}
        busyLabel={copy.saving}
      >
        {copy.save}
      </Button>
    </form>
  );
}

export function GlossaryPolicyPanel({ folder }: Readonly<{ folder: Folder }>) {
  const caps = useCapabilities(folder.id);
  const allowed = caps.can("glossary:read-approved");
  const policy = useGlossaryPolicy(folder.id, allowed);

  if (caps.isPending) return <Skeleton label={copy.loading} rows={3} />;
  if (!allowed) return <NotAvailable what={copy.notAvailable} />;
  if (policy.error)
    return (
      <ProblemAlert
        problem={problemOf(policy.error)}
        onRetry={() => void policy.refetch()}
      />
    );
  if (policy.data === undefined)
    return <Skeleton label={copy.loading} rows={3} />;
  const data = policy.data;
  const { every, matching } = data.effective;
  return (
    <Card title={copy.title}>
      <div className={styles.panel}>
        <p className={styles.intro}>{copy.intro}</p>
        <dl className={styles.facts}>
          <dt>{copy.effective}</dt>
          <dd>
            {!matching.active && !every.active ? (
              copy.none
            ) : (
              <span className={styles.panel}>
                {every.active ? (
                  <LevelLine mode="every" level={every} folderId={folder.id} />
                ) : null}
                {matching.active ? (
                  <LevelLine
                    mode="matching"
                    level={matching}
                    folderId={folder.id}
                  />
                ) : null}
              </span>
            )}
          </dd>
          <dt>{copy.own}</dt>
          <dd>{data.own ? copy.level(data.own.mode) : copy.ownNone}</dd>
        </dl>
        {caps.can("glossary:mandate") ? (
          <LevelForm
            key={data.own?.mode ?? "off"}
            policy={data}
            folderId={folder.id}
          />
        ) : null}
      </div>
    </Card>
  );
}
