// Send a test email from the Mail tab: one fixed message with the SAVED setup to the acting admin's
// own address. There is no recipient field (the server resolves the address from the signed-in
// admin). Every delivery result is an answer with an outcome code and is drawn as a fixed Alert
// from `mailCopy`; the server's own text never reaches the screen. "Accepted" means the mail
// server took the message, never that it arrived.
import { useState } from "react";
import type { Problem } from "@/api/problem";
import type { MailTestOut } from "@/api/types";
import { Alert } from "@/components/Alert";
import { Button } from "@/components/Button";
import { Dialog } from "@/components/Dialog";
import { ProblemAlert } from "@/components/ProblemAlert";
import { TextLink } from "@/components/TextLink";
import { useMe } from "@/features/access/useMe";
import { problemOf } from "@/lib/unexpected";
import { useSendMailTest } from "./api";
import { mailCopy, outcomeCopy } from "./mailCopy";
import styles from "./settings.module.css";
import { waitText } from "./waitText";

const PROFILE_EMAIL = "/account/profile#profile-email";

/** The refusals a local admin can fix on their own profile page. */
const LOCAL_REFUSALS: Partial<
  Record<string, { title: string; text: string; link: string }>
> = {
  "mail-test-no-address": mailCopy.testDialog.noAddressLocal,
  "mail-test-address-unusable": mailCopy.testDialog.addressUnusableLocal,
};

type SendMailTestDialogProps = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** The form holds changes that are not saved: the test still uses the saved setup. */
  draftDiffers: boolean;
  /** Mailpit evaluation is on: the message goes to the built-in test inbox. */
  mailpit: boolean;
};

/** What the mail server answered, drawn from the fixed copy of its outcome code. */
function TestOutcome({ result }: Readonly<{ result: MailTestOut | null }>) {
  if (result === null) return null;
  const outcome = outcomeCopy(result.outcome);
  return (
    <Alert intent={outcome.intent} title={outcome.label}>
      <div>{outcome.text}</div>
      {outcome.intent === "success" && result.sent_to ? (
        <div>{mailCopy.testDialog.sentTo(result.sent_to)}</div>
      ) : null}
    </Alert>
  );
}

/** A test that was not sent: no usable address, too many tests, or a general problem. */
function TestFailure({
  problem,
  entra,
  onLeave,
}: Readonly<{
  problem: Problem | null;
  entra: boolean;
  /** Closes the dialog before the profile page opens. */
  onLeave: () => void;
}>) {
  const copy = mailCopy.testDialog;
  if (problem === null) return null;
  if (problem.kind === "problem" && problem.status === 429) {
    return (
      <Alert intent="warning" title={copy.rateLimited.title}>
        {copy.rateLimited.text(waitText(problem))}
      </Alert>
    );
  }
  const refused =
    problem.kind === "problem" && problem.status === 409 ? problem.slug : null;
  if (refused === null)
    return <ProblemAlert problem={problem} context="action" />;
  const local = entra ? undefined : LOCAL_REFUSALS[refused];
  if (local === undefined) {
    return (
      <Alert intent="warning" title={copy.noAddressEntra.title}>
        {copy.noAddressEntra.text}
      </Alert>
    );
  }
  return (
    <Alert
      intent="warning"
      title={local.title}
      action={
        <TextLink to={PROFILE_EMAIL} onClick={onLeave}>
          {local.link}
        </TextLink>
      }
    >
      {local.text}
    </Alert>
  );
}

export function SendMailTestDialog({
  open,
  onOpenChange,
  draftDiffers,
  mailpit,
}: Readonly<SendMailTestDialogProps>) {
  const copy = mailCopy.testDialog;
  const send = useSendMailTest();
  const entra = useMe().data?.idp === "entra";
  const [result, setResult] = useState<MailTestOut | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);

  function close() {
    // The hook refreshes "Last test" when a test answers, even after this dialog closed.
    setResult(null);
    setProblem(null);
    send.reset();
    onOpenChange(false);
  }

  function submit() {
    setResult(null);
    setProblem(null);
    send.mutate(undefined, {
      onSuccess: setResult,
      onError: (error) => {
        setProblem(problemOf(error));
      },
    });
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (next) onOpenChange(true);
        else close();
      }}
      title={copy.title}
      description={copy.description}
      footer={
        <>
          <Button variant="outline-neutral" size="small" onClick={close}>
            {copy.close}
          </Button>
          <Button
            variant="primary"
            size="small"
            busy={send.isPending}
            busyLabel={mailCopy.sending}
            onClick={submit}
          >
            {mailCopy.sendTest}
          </Button>
        </>
      }
    >
      <div className={styles.stack}>
        {mailpit ? <Alert intent="info">{copy.mailpit}</Alert> : null}
        {draftDiffers ? (
          <Alert intent="info" title={copy.unsaved.title}>
            {copy.unsaved.text}
          </Alert>
        ) : null}
        <TestOutcome result={result} />
        <TestFailure problem={problem} entra={entra} onLeave={close} />
      </div>
    </Dialog>
  );
}
