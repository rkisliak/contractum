// Send a test email from the Mail tab: one fixed message with the SAVED setup to the acting admin's
// own address. There is no recipient field (the server resolves the address from the signed-in
// admin). Every delivery result is an answer with an outcome code and is drawn as a fixed Alert
// from `mailCopy`; the server's own text never reaches the screen. "Accepted" means the mail
// server took the message, never that it arrived.
import { useQueryClient } from "@tanstack/react-query";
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
import { settingsKeys, useSendMailTest } from "./api";
import { mailCopy, outcomeCopy } from "./mailCopy";
import styles from "./settings.module.css";
import { waitText } from "./waitText";

const PROFILE_EMAIL = "/account/profile#profile-email";

type SendMailTestDialogProps = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** The form holds changes that are not saved: the test still uses the saved setup. */
  draftDiffers: boolean;
  /** Mailpit evaluation is on: the message goes to the built-in test inbox. */
  mailpit: boolean;
};

export function SendMailTestDialog({
  open,
  onOpenChange,
  draftDiffers,
  mailpit,
}: SendMailTestDialogProps) {
  const copy = mailCopy.testDialog;
  const send = useSendMailTest();
  const queryClient = useQueryClient();
  const entra = useMe().data?.idp === "entra";
  const [result, setResult] = useState<MailTestOut | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);

  function close() {
    // A test that ran updates "Last test" on the Active setup card.
    if (result !== null) {
      void queryClient.invalidateQueries({ queryKey: settingsKeys.all });
    }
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

  const outcome = result === null ? null : outcomeCopy(result.outcome);
  const refused =
    problem?.kind === "problem" && problem.status === 409 ? problem.slug : null;
  const limited =
    problem?.kind === "problem" && problem.status === 429 ? problem : null;

  const profileLink = (label: string) => (
    <TextLink to={PROFILE_EMAIL} onClick={close}>
      {label}
    </TextLink>
  );

  let failure = null;
  if (refused === "mail-test-no-address" && !entra) {
    failure = (
      <Alert
        intent="warning"
        title={copy.noAddressLocal.title}
        action={profileLink(copy.noAddressLocal.link)}
      >
        {copy.noAddressLocal.text}
      </Alert>
    );
  } else if (refused === "mail-test-address-unusable" && !entra) {
    failure = (
      <Alert
        intent="warning"
        title={copy.addressUnusableLocal.title}
        action={profileLink(copy.addressUnusableLocal.link)}
      >
        {copy.addressUnusableLocal.text}
      </Alert>
    );
  } else if (refused !== null) {
    failure = (
      <Alert intent="warning" title={copy.noAddressEntra.title}>
        {copy.noAddressEntra.text}
      </Alert>
    );
  } else if (limited !== null) {
    failure = (
      <Alert intent="warning" title={copy.rateLimited.title}>
        {copy.rateLimited.text(waitText(limited))}
      </Alert>
    );
  } else if (problem !== null) {
    failure = <ProblemAlert problem={problem} context="action" />;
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
        {outcome === null ? null : (
          <Alert intent={outcome.intent} title={outcome.label}>
            <div>{outcome.text}</div>
            {outcome.intent === "success" && result?.sent_to ? (
              <div>{copy.sentTo(result.sent_to)}</div>
            ) : null}
          </Alert>
        )}
        {failure}
      </div>
    </Dialog>
  );
}
