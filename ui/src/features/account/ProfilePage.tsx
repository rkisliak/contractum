// /account/profile (quick 261119-16f): the signed-in person changes their own display name and,
// for a local account, their email address (the address Settings > Mail sends a test email to;
// `/account/profile#profile-email` focuses it). A local account edits and saves; a Microsoft Entra
// account (or a non-interactive credential) sees the name read-only with the reason and no email
// field. Save sends only what changed: the name through PATCH /me, the email through PUT
// /me/email. After a save the shared invalidation refreshes /me (Home, Your account, the account
// menu) and every principal name ("by whom" cells). The API re-checks.
import { useRouterState } from "@tanstack/react-router";
import { useMutation } from "@tanstack/react-query";
import { useEffect, useRef, useState, type SubmitEvent } from "react";
import { mapFieldErrors } from "@/api/fieldErrors";
import type { Problem } from "@/api/problem";
import { Button } from "@/components/Button";
import { Card } from "@/components/Card";
import { nameRuleError, TextField } from "@/components/form";
import { ProblemAlert } from "@/components/ProblemAlert";
import { useToast } from "@/components/Toast";
import { useMe } from "@/features/access/useMe";
import { idKeys, useApi, useSettle } from "@/features/admin/shared";
import { mailCopy } from "@/features/settings/mailCopy";
import { problemOf } from "@/lib/unexpected";
import { AccountHeader, AccountPending } from "./AccountFrame";
import { SessionsCard } from "./SessionsCard";
import styles from "./ProfilePage.module.css";

const MAX_LENGTH = 200;
const EMAIL_FIELD_ID = "profile-email";

export function checkDisplayName(value: string): string | undefined {
  const trimmed = value.trim();
  if (trimmed === "") return "Enter a display name.";
  if (trimmed.length > MAX_LENGTH) return "Use at most 200 characters.";
  return nameRuleError(value);
}

/**
 * What a refused save shows: the message under its field, and the alert for anything that field
 * does not cover.
 */
function refusalOf(error: unknown, bodyPointer: string, pointer: string) {
  const found = problemOf(error);
  const mapped = mapFieldErrors(found, {
    [bodyPointer]: "field",
    [pointer]: "field",
  });
  const uncovered =
    mapped.unmapped.length > 0 || Object.keys(mapped.fieldErrors).length === 0;
  return {
    fieldError: mapped.fieldErrors.field,
    problem: uncovered ? found : null,
  };
}

export function ProfilePage() {
  const api = useApi();
  const settle = useSettle();
  const toast = useToast();
  const me = useMe();
  const hash = useRouterState({ select: (state) => state.location.hash });
  const emailRef = useRef<HTMLInputElement>(null);
  const [draft, setDraft] = useState<string | null>(null);
  const [emailDraft, setEmailDraft] = useState<string | null>(null);
  const [error, setError] = useState<string | undefined>();
  const [emailError, setEmailError] = useState<string | undefined>();
  const [problem, setProblem] = useState<Problem | null>(null);

  const saveName = useMutation({
    mutationFn: async (name: string) => {
      await api.PATCH("/api/v1/identity/me", {
        body: { display_name: name },
      });
    },
  });
  const saveEmail = useMutation({
    mutationFn: async (email: string | null) => {
      await api.PUT("/api/v1/identity/me/email", { body: { email } });
    },
  });
  const saving = saveName.isPending || saveEmail.isPending;

  // The link from a refused test email lands here: put the cursor in the address field.
  const emailFieldShown = me.data?.idp === "local" && me.data.interactive;
  useEffect(() => {
    if (emailFieldShown && hash.replace(/^#/, "") === EMAIL_FIELD_ID) {
      emailRef.current?.focus();
    }
  }, [emailFieldShown, hash]);

  const header = <AccountHeader title="Profile" />;

  if (me.isError || me.data === undefined)
    return <AccountPending title="Profile" me={me} />;

  const current = me.data.display_name;
  const currentEmail = me.data.email ?? "";
  const editable = me.data.idp === "local" && me.data.interactive;

  async function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    setProblem(null);
    setEmailError(undefined);
    const value = draft ?? current;
    const found = checkDisplayName(value);
    setError(found);
    if (found !== undefined) return;
    const email = (emailDraft ?? currentEmail).trim();
    const emailChanged = email !== currentEmail.trim();
    // A save with nothing changed still sends the name, as it always did.
    const nameChanged = value.trim() !== current;
    const sendName = nameChanged || !emailChanged;

    if (sendName) {
      try {
        await saveName.mutateAsync(value.trim());
      } catch (error_) {
        // Body validation answers /body/display_name; a domain refusal /display_name.
        const refused = refusalOf(
          error_,
          "/body/display_name",
          "/display_name",
        );
        setError(refused.fieldError);
        setProblem(refused.problem);
        return;
      }
      setDraft(null);
      toast({ title: "Display name saved.", intent: "success" });
    }
    if (emailChanged) {
      try {
        await saveEmail.mutateAsync(email === "" ? null : email);
      } catch (error_) {
        const refused = refusalOf(error_, "/body/email", "/email");
        setEmailError(refused.fieldError);
        setProblem(refused.problem);
        // The name (if it was sent) is saved: refresh what shows it, keep the email draft.
        if (sendName)
          void settle(
            idKeys.users,
            idKeys.principalName,
            idKeys.principalNames,
          );
        return;
      }
      toast({ title: mailCopy.profileEmail.saved, intent: "success" });
    }
    // Wait for the refreshed /me before showing it, so the fields never flash the old values.
    await settle(idKeys.users, idKeys.principalName, idKeys.principalNames);
    setEmailDraft(null);
  }

  return (
    <>
      {header}
      <Card title="Profile">
        <form
          className={styles.form}
          noValidate
          onSubmit={(event) => {
            void onSubmit(event);
          }}
        >
          {problem ? (
            <ProblemAlert
              problem={problem}
              context="action"
              fieldLabels={{
                "/body/display_name": "Display name",
                "/display_name": "Display name",
                "/body/email": mailCopy.profileEmail.label,
                "/email": mailCopy.profileEmail.label,
              }}
            />
          ) : null}
          {editable ? (
            <TextField
              id="display-name"
              label="Display name"
              autoComplete="name"
              maxLength={MAX_LENGTH}
              helper="Shown across the app and in the audit log."
              value={draft ?? current}
              error={
                error ?? (draft === null ? undefined : nameRuleError(draft))
              }
              onChange={(event) => {
                setDraft(event.target.value);
              }}
            />
          ) : (
            <TextField
              id="display-name"
              label="Display name"
              autoComplete="name"
              readOnly
              helper={
                me.data.idp === "entra"
                  ? "Your name comes from Microsoft Entra ID"
                  : "Sign in interactively to change your display name."
              }
              value={current}
            />
          )}
          {editable ? (
            <TextField
              id={EMAIL_FIELD_ID}
              ref={emailRef}
              type="email"
              label={mailCopy.profileEmail.label}
              autoComplete="email"
              optional
              helper={mailCopy.profileEmail.helper}
              value={emailDraft ?? currentEmail}
              error={emailError}
              onChange={(event) => {
                setEmailDraft(event.target.value);
              }}
            />
          ) : null}
          {editable ? (
            <div>
              <Button
                type="submit"
                variant="primary"
                size="small"
                busy={saving}
                busyLabel="Saving…"
              >
                Save
              </Button>
            </div>
          ) : null}
        </form>
      </Card>
      <SessionsCard mode="self" />
    </>
  );
}
