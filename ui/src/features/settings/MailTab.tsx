// Settings > Mail (Phase 17): how the platform sends email. The Active setup card says what mail
// does now; below it a Global admin chooses SMTP or Microsoft Graph, fills one method card and
// confirms with their own password. Helm management shows a view-only card instead of the form.
// Secrets are write-only: the tab holds only what is being typed, clears it after every save, and
// never renders, stores or caches a stored value. Every string comes from `mailCopy.ts`.
import {
  CircleDashed,
  FlaskConical,
  Lock,
  Pencil,
  TriangleAlert,
  CircleCheck,
  UserCog,
  type LucideIcon,
} from "lucide-react";
import {
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
  type RefObject,
  type SubmitEvent,
} from "react";
import { mapFieldErrors } from "@/api/fieldErrors";
import type { Problem } from "@/api/problem";
import type { MailState, SettingsOut, SettingsSection } from "@/api/types";
import { Alert } from "@/components/Alert";
import { Badge, type BadgeProps } from "@/components/Badge";
import { Button } from "@/components/Button";
import { Card } from "@/components/Card";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { PasswordField, SelectField, TextField } from "@/components/form";
import { ProblemAlert } from "@/components/ProblemAlert";
import { SegmentedControl } from "@/components/SegmentedControl";
import { TextLink } from "@/components/TextLink";
import { formatDateTime } from "@/features/admin/shared";
import { useMe } from "@/features/access/useMe";
import { problemOf } from "@/lib/unexpected";
import { useMailStepUpStart, useResetMail, useSaveMail } from "./api";
import {
  MAIL_PRESETS,
  MAILPIT_SWITCH_URL,
  MAIL_RUNBOOK_URL,
  mailCopy,
  outcomeCopy,
  type MailPresetId,
} from "./mailCopy";
import { MailExpiryNotice, formatExpiryDate } from "./MailExpiryNotice";
import { mailExpiryApplies } from "./mailExpiry";
import {
  applyPreset,
  buildBody,
  destinationChanged,
  draftOf,
  FIELD_POINTERS,
  missingFields,
  presetOf,
  sameDraft,
  SLOT_OF,
  storedProvider,
  tooLong,
  type MailDraft,
  type MailMethod,
} from "./mailDraft";
import {
  clearMailStepUpFailure,
  clearMailStepUpGrant,
  mailStepUpGrant,
  mailStepUpState,
  subscribeMailStepUp,
} from "./mailStepUp";
import { SaveProblem } from "./SaveProblem";
import { SecretField } from "./SecretField";
import { SendMailTestDialog } from "./SendMailTestDialog";
import styles from "./settings.module.css";

type MailTabProps = {
  section: SettingsSection;
  choices: SettingsOut["choices"];
  onReload: () => void;
};

type Notice = "saved" | "reset" | "helm" | "secret-store" | null;

/** Why an Entra admin's tab is locked although they tried to unlock it. */
type StepUpNote = "invalid" | "return-failed" | "unavailable";

const noteCopy: Record<StepUpNote, { title: string; text: string }> = {
  invalid: mailCopy.entraGrantInvalid,
  "return-failed": mailCopy.entraReturnFailed,
  unavailable: mailCopy.entraUnavailable,
};

const SOURCE_BADGE: Record<
  MailState["source"],
  { intent: BadgeProps["intent"]; icon: LucideIcon; label: string }
> = {
  helm: { intent: "neutral", icon: Lock, label: mailCopy.source.helm },
  admin: { intent: "brand", icon: UserCog, label: mailCopy.source.admin },
  default: {
    intent: "neutral",
    icon: CircleDashed,
    label: mailCopy.source.default,
  },
};

function tlsWord(tls: string | null): string {
  if (tls === "implicit") return mailCopy.encryption.implicit;
  if (tls === "starttls") return mailCopy.encryption.starttls;
  return tls ?? "";
}

/** Focuses the first input or button in a box; the browser scrolls it into view. */
function focusFirstControl(box: HTMLElement | null) {
  box?.querySelector<HTMLElement>("input, button")?.focus();
}

function Fact({
  term,
  children,
}: Readonly<{ term: string; children: ReactNode }>) {
  return (
    <>
      <dt>{term}</dt>
      <dd>{children}</dd>
    </>
  );
}

/** The last test or the last send: an outcome badge and when, or "Never". */
function ResultFact({
  term,
  result,
}: Readonly<{
  term: string;
  result: MailState["last_test"];
}>) {
  if (result === null) {
    return (
      <Fact term={term}>
        <Badge intent="neutral" icon={CircleDashed}>
          {mailCopy.never}
        </Badge>
      </Fact>
    );
  }
  const copy = outcomeCopy(result.outcome);
  return (
    <Fact term={term}>
      <span className={styles.fieldMeta}>
        <Badge
          intent={copy.intent === "success" ? "success" : "warning"}
          icon={copy.intent === "success" ? CircleCheck : TriangleAlert}
        >
          {copy.label}
        </Badge>
        {result.at === null ? null : <span>{formatDateTime(result.at)}</span>}
      </span>
    </Fact>
  );
}

function ActiveSetupCard({
  mail,
  onTest,
}: Readonly<{
  mail: MailState;
  onTest: () => void;
}>) {
  const source = SOURCE_BADGE[mail.source];
  const server = mail.active_server;
  // Under Helm the view-only card below carries the connection details, so the row is left out.
  const showServer = !mail.managed_by_helm && server !== null;
  const graphInForce =
    mail.active_method === "graph" && mail.source === "admin";
  return (
    <Card
      title={mailCopy.activeSetupTitle}
      footer={
        <Button variant="outline-neutral" size="small" onClick={onTest}>
          {mailCopy.sendTest}
        </Button>
      }
    >
      <div className={styles.stack}>
        {mail.source === "default" ? <p>{mailCopy.defaultSetup}</p> : null}
        <dl className={styles.facts}>
          <Fact term={mailCopy.fact.method}>
            {mail.active_method === "mailpit" ? (
              <Badge intent="warning" icon={FlaskConical}>
                {mailCopy.method.mailpit}
              </Badge>
            ) : (
              mailCopy.method[mail.active_method]
            )}
          </Fact>
          <Fact term={mailCopy.fact.source}>
            <Badge intent={source.intent} icon={source.icon}>
              {source.label}
            </Badge>
          </Fact>
          {showServer ? (
            <Fact term={mailCopy.fact.server}>
              {server.kind === "graph" ? (
                <span className={styles.ident}>{server.mailbox}</span>
              ) : (
                <>
                  <span className={styles.ident}>
                    {server.host}:{server.port}
                  </span>
                  {" · "}
                  {tlsWord(server.tls)}
                </>
              )}
            </Fact>
          ) : null}
          <ResultFact term={mailCopy.fact.lastTest} result={mail.last_test} />
          <ResultFact term={mailCopy.fact.lastSend} result={mail.last_send} />
          {graphInForce ? (
            <Fact term={mailCopy.fact.secretExpires}>
              {mail.secret_expiry === null ? (
                mailCopy.notRecorded
              ) : (
                <>
                  {formatExpiryDate(mail.secret_expiry.expires_on)}
                  {mail.secret_expiry.days_left >= 0
                    ? ` (${mailCopy.daysLeft(mail.secret_expiry.days_left)})`
                    : null}
                </>
              )}
            </Fact>
          ) : null}
        </dl>
      </div>
    </Card>
  );
}

function SecretBadge({ has }: { has: boolean }) {
  return has ? (
    <Badge intent="success" icon={CircleCheck}>
      {mailCopy.secret.set}
    </Badge>
  ) : (
    <Badge intent="neutral" icon={CircleDashed}>
      {mailCopy.secret.notSet}
    </Badge>
  );
}

function HelmCard({ mail }: Readonly<{ mail: MailState }>) {
  const helm = mail.helm_smtp;
  return (
    <Card title={mailCopy.helmCardTitle}>
      {helm === null ? null : (
        <dl className={styles.facts}>
          <Fact term={mailCopy.host}>
            <span className={styles.ident}>{helm.host ?? ""}</span>
          </Fact>
          <Fact term={mailCopy.port}>{helm.port}</Fact>
          <Fact term={mailCopy.encryptionLabel}>{tlsWord(helm.tls)}</Fact>
          <Fact term={mailCopy.username}>
            <span className={styles.ident}>{helm.username ?? ""}</span>
          </Fact>
          <Fact term={mailCopy.secret.smtp_password.label}>
            <SecretBadge has={helm.password_set} />
          </Fact>
        </dl>
      )}
    </Card>
  );
}

type EditDraft = <K extends keyof MailDraft>(
  key: K,
  value: MailDraft[K],
) => void;

type MethodCardProps = {
  /** Bumped to remount the fields, so the secret control starts in its stored state. */
  epoch: number;
  draft: MailDraft;
  errors: Record<string, string>;
  secretState: MailState["secrets"]["smtp_password"];
  destinationChanged: boolean;
  secret: string;
  onSecret: (value: string) => void;
  onEdit: EditDraft;
};

function SmtpCard({
  epoch,
  draft,
  errors,
  secretState,
  destinationChanged,
  secret,
  onSecret,
  onEdit,
  onDraft,
}: Readonly<
  MethodCardProps & {
    onDraft: (update: (current: MailDraft) => MailDraft) => void;
  }
>) {
  const preset = presetOf(draft);
  const presetHint = MAIL_PRESETS.find((item) => item.id === preset)?.hint;
  return (
    <Card title={mailCopy.smtpCardTitle}>
      <div className={styles.measure} key={epoch}>
        <SelectField
          id="mail-preset"
          label={mailCopy.preset}
          helper={presetHint ?? undefined}
          value={preset}
          options={MAIL_PRESETS.map((item) => ({
            value: item.id,
            label: item.label,
          }))}
          onChange={(event) => {
            onDraft((current) =>
              applyPreset(current, event.target.value as MailPresetId),
            );
          }}
        />
        <div className={styles.pair}>
          <TextField
            id="mail-host"
            label={mailCopy.host}
            autoComplete="off"
            value={draft.host}
            title={draft.host}
            error={errors.host}
            onChange={(event) => {
              onEdit("host", event.target.value);
            }}
          />
          <TextField
            id="mail-port"
            label={mailCopy.port}
            helper={mailCopy.portHelper}
            autoComplete="off"
            inputMode="numeric"
            value={draft.port}
            error={errors.port}
            onChange={(event) => {
              onEdit("port", event.target.value);
            }}
          />
        </div>
        <SelectField
          id="mail-tls"
          label={mailCopy.encryptionLabel}
          value={draft.tls}
          options={[
            { value: "starttls", label: mailCopy.encryption.starttls },
            {
              value: "implicit",
              label: mailCopy.encryption.implicitOption,
            },
          ]}
          onChange={(event) => {
            onEdit(
              "tls",
              event.target.value === "implicit" ? "implicit" : "starttls",
            );
          }}
        />
        <TextField
          id="mail-username"
          label={mailCopy.username}
          autoComplete="off"
          value={draft.username}
          title={draft.username}
          error={errors.username}
          onChange={(event) => {
            onEdit("username", event.target.value);
          }}
        />
        <SecretField
          label={mailCopy.secret.smtp_password.label}
          slot="smtp_password"
          serverState={secretState}
          destinationChanged={destinationChanged}
          value={secret}
          error={errors.smtp_password}
          onChange={onSecret}
        />
      </div>
    </Card>
  );
}

function GraphCard({
  epoch,
  draft,
  errors,
  secretState,
  destinationChanged,
  secret,
  secretBox,
  onSecret,
  onEdit,
}: Readonly<
  MethodCardProps & { secretBox: RefObject<HTMLDivElement | null> }
>) {
  return (
    <Card title={mailCopy.graphCardTitle}>
      <div className={styles.measure} key={epoch}>
        <Alert
          intent="warning"
          title={mailCopy.graphRbac.title}
          action={
            <TextLink href={MAIL_RUNBOOK_URL} external>
              {mailCopy.graphRbac.link}
            </TextLink>
          }
        >
          {mailCopy.graphRbac.text}
        </Alert>
        <TextField
          id="mail-tenant"
          label={mailCopy.tenantId}
          helper={mailCopy.tenantIdHelper}
          autoComplete="off"
          value={draft.tenantId}
          title={draft.tenantId}
          error={errors.tenantId}
          onChange={(event) => {
            onEdit("tenantId", event.target.value);
          }}
        />
        <TextField
          id="mail-client"
          label={mailCopy.clientId}
          helper={mailCopy.clientIdHelper}
          autoComplete="off"
          value={draft.clientId}
          title={draft.clientId}
          error={errors.clientId}
          onChange={(event) => {
            onEdit("clientId", event.target.value);
          }}
        />
        <div id="mail-graph-secret" ref={secretBox}>
          <SecretField
            label={mailCopy.secret.graph_client_secret.label}
            slot="graph_client_secret"
            serverState={secretState}
            destinationChanged={destinationChanged}
            value={secret}
            error={errors.graph_client_secret}
            onChange={onSecret}
          />
        </div>
        <TextField
          id="mail-expiry"
          type="date"
          label={mailCopy.expiryField}
          helper={
            draft.expiry === ""
              ? `${mailCopy.expiryHelper} ${mailCopy.expiryHelperEmpty}`
              : mailCopy.expiryHelper
          }
          autoComplete="off"
          optional
          value={draft.expiry}
          error={errors.expiry}
          onChange={(event) => {
            onEdit("expiry", event.target.value);
          }}
        />
        <TextField
          id="mail-mailbox"
          type="email"
          label={mailCopy.mailbox}
          helper={mailCopy.mailboxHelper}
          autoComplete="off"
          value={draft.mailbox}
          title={draft.mailbox}
          error={errors.mailbox}
          onChange={(event) => {
            onEdit("mailbox", event.target.value);
          }}
        />
      </div>
    </Card>
  );
}

function MailNotices({
  mail,
  entra,
  unlocked,
  onReplaceSecret,
}: Readonly<{
  mail: MailState;
  entra: boolean;
  unlocked: boolean;
  onReplaceSecret: () => void;
}>) {
  const unreadable =
    mail.secrets.smtp_password === "unreadable" ||
    mail.secrets.graph_client_secret === "unreadable";
  return (
    <>
      {mailExpiryApplies(mail) ? (
        <MailExpiryNotice
          expiry={mail.secret_expiry}
          action={
            entra ? undefined : (
              <TextLink
                href="#mail-graph-secret"
                onClick={(event) => {
                  event.preventDefault();
                  onReplaceSecret();
                }}
              >
                {mailCopy.expiry.replaceLink}
              </TextLink>
            )
          }
        />
      ) : null}
      {unreadable && mail.source === "admin" ? (
        <Alert intent="warning" title={mailCopy.secretUnreadable.title}>
          {mailCopy.secretUnreadable.text}
        </Alert>
      ) : null}
      {mail.mailpit_evaluation ? (
        <Alert
          intent="warning"
          title={mailCopy.mailpit.title}
          action={
            <TextLink href={MAILPIT_SWITCH_URL} external>
              {mailCopy.mailpit.link}
            </TextLink>
          }
        >
          {mailCopy.mailpit.text}
        </Alert>
      ) : null}
      {mail.managed_by_helm ? (
        <Alert intent="info" title={mailCopy.helmManaged.title}>
          {mailCopy.helmManaged.text}
        </Alert>
      ) : null}
      {entra && unlocked && !mail.managed_by_helm ? (
        <Alert intent="info" title={mailCopy.entraUnlocked.title}>
          {mailCopy.entraUnlocked.text}
        </Alert>
      ) : null}
    </>
  );
}

function SaveResult({
  notice,
  problem,
  onReload,
}: Readonly<{
  notice: Notice;
  problem: Problem | null;
  onReload: () => void;
}>) {
  return (
    <>
      {notice === "saved" ? (
        <Alert intent="success" title={mailCopy.saved.title}>
          {mailCopy.saved.text}
        </Alert>
      ) : null}
      {notice === "reset" ? (
        <Alert intent="success">{mailCopy.resetDone}</Alert>
      ) : null}
      {notice === "helm" ? (
        <Alert
          intent="warning"
          title={mailCopy.helmNow.title}
          action={
            <Button variant="outline-neutral" size="small" onClick={onReload}>
              {mailCopy.reload}
            </Button>
          }
        >
          {mailCopy.helmNow.text}
        </Alert>
      ) : null}
      {notice === "secret-store" ? (
        <Alert intent="warning" title={mailCopy.secretStoreUnavailable.title}>
          {mailCopy.secretStoreUnavailable.text}
        </Alert>
      ) : null}
      {problem ? <SaveProblem problem={problem} onReload={onReload} /> : null}
    </>
  );
}

/** The refusals after which an Entra admin has to sign in with Microsoft again. */
function relockReason(status: number, slug: string | null): StepUpNote | null {
  if (status !== 403) return null;
  if (slug === "step-up-unavailable") return "unavailable";
  if (slug === "step-up-invalid" || slug === "step-up-required")
    return "invalid";
  return null;
}

/** The refusals that say the setup cannot be changed here at all. */
function blockedNotice(status: number, slug: string | null): Notice {
  if (status === 409 && slug === "settings-managed-by-helm") return "helm";
  if (status === 503 && slug === "secret-store-unavailable")
    return "secret-store";
  return null;
}

/** What the form refuses before anything is sent. */
function formErrors({
  draft,
  typed,
  secretNeeded,
  passwordMissing,
}: {
  draft: MailDraft;
  typed: string;
  secretNeeded: boolean;
  passwordMissing: boolean;
}): Record<string, string> {
  const found: Record<string, string> = {
    ...missingFields(draft, mailCopy.fieldRequired, mailCopy.portError),
  };
  const slot = SLOT_OF[draft.method];
  if (tooLong(typed)) found[slot] = mailCopy.secret.tooLong;
  else if (secretNeeded && typed === "") found[slot] = mailCopy.secret.empty;
  if (passwordMissing) found.password = mailCopy.passwordRequired;
  return found;
}

/** An Entra admin's locked tab: why it is locked, and the button that starts the sign-in. */
function LockedSetupCard({
  note,
  startProblem,
  opening,
  onEdit,
}: Readonly<{
  note: StepUpNote | null;
  startProblem: Problem | null;
  opening: boolean;
  onEdit: () => void;
}>) {
  return (
    <Card title={mailCopy.changeSetupCardTitle}>
      <div className={styles.stack}>
        {note === null ? null : (
          <Alert intent="warning" title={noteCopy[note].title}>
            {noteCopy[note].text}
          </Alert>
        )}
        {startProblem ? (
          <ProblemAlert problem={startProblem} context="action" />
        ) : null}
        <p>{mailCopy.entraLocked}</p>
        {note === "unavailable" ? null : (
          <div className={styles.actions}>
            <Button
              variant="primary"
              size="small"
              icon={Pencil}
              busy={opening}
              busyLabel={mailCopy.openingMicrosoft}
              onClick={onEdit}
            >
              {mailCopy.editSetup}
            </Button>
          </div>
        )}
      </div>
    </Card>
  );
}

function MailBody({
  section,
  mail,
  onReload,
}: Readonly<{
  section: SettingsSection;
  mail: MailState;
  onReload: () => void;
}>) {
  const me = useMe();
  const entra = me.data?.idp === "entra";
  const save = useSaveMail();
  const reset = useResetMail();
  const startStepUp = useMailStepUpStart();
  // An Entra admin edits only while this tab holds the grant of a fresh Microsoft sign-in.
  const stepUp = useSyncExternalStore(subscribeMailStepUp, mailStepUpState);
  const unlocked = !entra || stepUp.held;

  const storedDraft = draftOf(section.values);
  const provider = storedProvider(section.values);
  const [draft, setDraft] = useState<MailDraft>(storedDraft);
  const [smtpPassword, setSmtpPassword] = useState("");
  const [graphSecret, setGraphSecret] = useState("");
  const [password, setPassword] = useState("");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [problem, setProblem] = useState<Problem | null>(null);
  const [notice, setNotice] = useState<Notice>(null);
  // Bumped after a save, a reset or a discard so the secret controls start in their stored state.
  const [epoch, setEpoch] = useState(0);
  const [resetOpen, setResetOpen] = useState(false);
  const [testOpen, setTestOpen] = useState(false);
  // The failure of the return from Microsoft is read once, then forgotten by the module.
  const [note, setNote] = useState<StepUpNote | null>(stepUp.failure);
  const [startProblem, setStartProblem] = useState<Problem | null>(null);
  const [redirecting, setRedirecting] = useState(false);
  const graphSecretBox = useRef<HTMLDivElement>(null);

  // A new etag (a save, a reload, someone else's save) means new stored values: take them.
  const [seen, setSeen] = useState(section.etag);
  if (seen !== section.etag) {
    setSeen(section.etag);
    setDraft(storedDraft);
    setSmtpPassword("");
    setGraphSecret("");
    setPassword("");
    setErrors({});
    setProblem(null);
    setEpoch((value) => value + 1);
  }

  // "Replace client secret" in the expiry notice: focusing scrolls the field into view. When the
  // draft is on SMTP the Graph card is drawn first, so the focus waits for that render.
  const focusRequested = useRef(false);
  useEffect(() => {
    if (!focusRequested.current || draft.method !== "graph") return;
    focusRequested.current = false;
    focusFirstControl(graphSecretBox.current);
  }, [draft.method]);

  const slot = SLOT_OF[draft.method];
  const typed = draft.method === "smtp" ? smtpPassword : graphSecret;
  const changed = destinationChanged(draft, storedDraft, provider);
  const secretState = mail.secrets[slot];
  const secretNeeded = secretState !== "set" || changed;
  const passwordNeeded = changed || typed !== "";
  const differs =
    !sameDraft(draft, storedDraft) || smtpPassword !== "" || graphSecret !== "";

  const clearTyped = () => {
    setSmtpPassword("");
    setGraphSecret("");
    setPassword("");
    setEpoch((value) => value + 1);
  };

  useEffect(() => {
    clearMailStepUpFailure();
  }, []);

  // The grant is spent, expired or refused: the form closes and nothing typed is kept.
  function relock(reason: StepUpNote) {
    clearMailStepUpGrant();
    clearTyped();
    setNotice(null);
    setNote(reason);
  }

  function editSetup() {
    setNote(null);
    setStartProblem(null);
    setRedirecting(true);
    startStepUp.mutate(undefined, {
      onError: (error) => {
        setRedirecting(false);
        const found = problemOf(error);
        if (
          found.kind === "problem" &&
          found.status === 403 &&
          found.slug === "step-up-unavailable"
        ) {
          setNote("unavailable");
        } else {
          setStartProblem(found);
        }
      },
    });
  }

  function chooseMethod(method: MailMethod) {
    setDraft((current) => ({ ...current, method }));
    setSmtpPassword("");
    setGraphSecret("");
    setErrors({});
  }

  function edit<K extends keyof MailDraft>(key: K, value: MailDraft[K]) {
    setDraft((current) => ({ ...current, [key]: value }));
  }

  // "Replace client secret" focuses the field at once on Graph, else after the switch to it.
  function replaceSecret() {
    if (draft.method === "graph") {
      focusFirstControl(graphSecretBox.current);
      return;
    }
    focusRequested.current = true;
    chooseMethod("graph");
  }

  function failed(error: unknown) {
    const found = problemOf(error);
    const status = found.kind === "problem" ? found.status : 0;
    const slug = found.kind === "problem" ? found.slug : null;
    const lock = entra ? relockReason(status, slug) : null;
    if (lock !== null) {
      relock(lock);
      return;
    }
    if (status === 403 && slug === "step-up-invalid") {
      setErrors({ password: mailCopy.wrongPassword });
      setPassword("");
      return;
    }
    if (status === 403 && slug === "step-up-required") {
      setErrors({ password: mailCopy.passwordRequired });
      return;
    }
    const blocked = blockedNotice(status, slug);
    if (blocked !== null) {
      setNotice(blocked);
      return;
    }
    const mapped = mapFieldErrors(found, FIELD_POINTERS);
    const fields = { ...mapped.fieldErrors };
    // The host and port messages are fixed: the server never says which rule refused them.
    if (fields.host !== undefined) fields.host = mailCopy.hostError;
    if (fields.port !== undefined) fields.port = mailCopy.portError;
    setErrors(fields);
    setProblem(
      mapped.unmapped.length > 0 || Object.keys(fields).length === 0
        ? found
        : null,
    );
  }

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const found = formErrors({
      draft,
      typed,
      secretNeeded,
      passwordMissing: !entra && passwordNeeded && password === "",
    });
    setNotice(null);
    setProblem(null);
    setErrors(found);
    if (Object.keys(found).length > 0) return;
    // The Microsoft sign-in confirms a change the way the password does: only a bound field or a
    // typed secret needs it. An expired grant is not sent; the tab asks for a new sign-in.
    const grant = entra && passwordNeeded ? mailStepUpGrant() : null;
    if (entra && passwordNeeded && grant === null) {
      relock("invalid");
      return;
    }
    save.mutate(
      {
        body: buildBody(
          draft,
          typed,
          !entra && passwordNeeded ? password : "",
          grant ?? "",
        ),
        etag: section.etag,
      },
      {
        onSuccess: () => {
          setNotice("saved");
          clearTyped();
          if (entra) clearMailStepUpGrant();
        },
        onError: failed,
      },
    );
  }

  function discard() {
    setDraft(storedDraft);
    setErrors({});
    setProblem(null);
    clearTyped();
  }

  // Saving one method removes the other's stored secret: say so only when a stored one is at stake.
  const otherSlot = SLOT_OF[draft.method === "smtp" ? "graph" : "smtp"];
  const losesSecret =
    provider !== null &&
    provider !== draft.method &&
    mail.secrets[otherSlot] !== "not-set";

  const helmView = mail.managed_by_helm;

  const notices = (
    <MailNotices
      mail={mail}
      entra={entra}
      unlocked={unlocked}
      onReplaceSecret={replaceSecret}
    />
  );

  const testDialog = (
    <SendMailTestDialog
      open={testOpen}
      onOpenChange={setTestOpen}
      draftDiffers={differs}
      mailpit={mail.mailpit_evaluation}
    />
  );
  const openTest = () => {
    setTestOpen(true);
  };

  // What the last save or reset answered, next to the buttons that caused it.
  const result = (
    <SaveResult notice={notice} problem={problem} onReload={onReload} />
  );

  const resetButton =
    mail.source === "admin" ? (
      <Button
        variant="ghost"
        size="small"
        className={styles.actionsEnd}
        onClick={() => {
          setResetOpen(true);
        }}
      >
        {mailCopy.reset}
      </Button>
    ) : null;

  const resetDialog = (
    <ConfirmDialog
      open={resetOpen}
      onOpenChange={setResetOpen}
      title={mailCopy.resetConfirm.title}
      body={mailCopy.resetConfirm.body}
      objectName="my setup"
      dismissLabel={mailCopy.resetConfirm.cancel}
      confirmLabel={mailCopy.resetConfirm.confirm}
      busyLabel={mailCopy.resetting}
      onConfirm={async () => {
        await reset.mutateAsync({ etag: section.etag });
        setNotice("reset");
        setProblem(null);
        setErrors({});
        clearTyped();
      }}
    />
  );

  if (helmView) {
    return (
      <div className={styles.wide}>
        {notices}
        <ActiveSetupCard mail={mail} onTest={openTest} />
        <HelmCard mail={mail} />
        {testDialog}
      </div>
    );
  }

  if (!unlocked) {
    return (
      <div className={styles.wide}>
        {notices}
        <ActiveSetupCard mail={mail} onTest={openTest} />
        <LockedSetupCard
          note={note}
          startProblem={startProblem}
          opening={startStepUp.isPending || redirecting}
          onEdit={editSetup}
        />
        {result}
        {resetButton === null ? null : (
          <div className={styles.actions}>{resetButton}</div>
        )}
        {resetDialog}
        {testDialog}
      </div>
    );
  }

  return (
    <div className={styles.wide}>
      {notices}
      <ActiveSetupCard mail={mail} onTest={openTest} />
      <form className={styles.wide} noValidate onSubmit={submit}>
        <Card title={mailCopy.deliveryMethod}>
          <div className={styles.stack}>
            <SegmentedControl<MailMethod>
              label={mailCopy.deliveryMethod}
              value={draft.method}
              options={[
                { value: "smtp", label: mailCopy.method.smtp },
                { value: "graph", label: mailCopy.method.graph },
              ]}
              onChange={chooseMethod}
            />
            {losesSecret ? (
              <p className={styles.fieldMeta}>{mailCopy.methodSwitchHelper}</p>
            ) : null}
          </div>
        </Card>
        {draft.method === "smtp" ? (
          <SmtpCard
            epoch={epoch}
            draft={draft}
            errors={errors}
            secretState={mail.secrets.smtp_password}
            destinationChanged={changed}
            secret={smtpPassword}
            onSecret={setSmtpPassword}
            onDraft={setDraft}
            onEdit={edit}
          />
        ) : (
          <GraphCard
            epoch={epoch}
            draft={draft}
            errors={errors}
            secretState={mail.secrets.graph_client_secret}
            destinationChanged={changed}
            secret={graphSecret}
            secretBox={graphSecretBox}
            onSecret={setGraphSecret}
            onEdit={edit}
          />
        )}
        {entra ? null : (
          <Card title={mailCopy.confirmCardTitle}>
            <div className={styles.measure}>
              <PasswordField
                id="mail-password"
                label={mailCopy.yourPassword}
                helper={mailCopy.yourPasswordHelper}
                autoComplete="current-password"
                value={password}
                error={errors.password}
                onChange={(event) => {
                  setPassword(event.target.value);
                }}
              />
            </div>
          </Card>
        )}
        {result}
        <div className={styles.actions}>
          <Button
            type="submit"
            variant="primary"
            size="small"
            busy={save.isPending}
            busyLabel={mailCopy.saving}
          >
            {mailCopy.save}
          </Button>
          {differs ? (
            <Button variant="ghost" size="small" onClick={discard}>
              {mailCopy.discard}
            </Button>
          ) : null}
          {resetButton}
        </div>
      </form>
      {resetDialog}
      {testDialog}
    </div>
  );
}

export function MailTab({ section, onReload }: Readonly<MailTabProps>) {
  const mail = section.mail;
  if (mail === null || mail === undefined) {
    return (
      <Alert
        intent="warning"
        title={mailCopy.stateMissing.title}
        action={
          <Button variant="outline-neutral" size="small" onClick={onReload}>
            {mailCopy.reload}
          </Button>
        }
      >
        {mailCopy.stateMissing.text}
      </Alert>
    );
  }
  return <MailBody section={section} mail={mail} onReload={onReload} />;
}
