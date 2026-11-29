#!/usr/bin/env bash
# Create the Kubernetes Secrets the contractum chart expects, with fresh random values.
#
#   NAMESPACE=contractum KUBE_CONTEXT=my-cluster bash scripts/create-secrets.sh
#
# Values come from the same generator docker compose uses (infra/dev-init/generate.py), run in the
# identity image, so the files and their names match what each service reads from /run/secrets.
# A Secret that already exists is left untouched: regenerating database or NATS passwords would
# lock the services out of a database that already holds the old ones. The generated files live
# only in a temporary Docker volume that is removed at the end.
#
# The generator also makes the mail key pair: the public key goes into the identity Secret and the
# private key into the mail Secret (dc-mail). An existing release that has no key pair gets one from
# scripts/add-mail-keys.sh.
#
# Optional environment:
#   IMAGE        identity image to run the generator (default contractum/identity:dev)
#   TLS_CERT, TLS_KEY   your certificate and key for the gateway (PEM files). Without them the
#                       gateway gets a self-signed development certificate for localhost only.
#   SMTP_PASSWORD       adds the key smtp_password to a new mail Secret (the SMTP relay password)
#   SKIP_BUNDLED=1      do not create the bundled Postgres and NATS Secrets (external servers)
set -euo pipefail

NAMESPACE="${NAMESPACE:-contractum}"
IMAGE="${IMAGE:-contractum/identity:dev}"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"
KUBECTL=(kubectl)
[ -n "${KUBE_CONTEXT:-}" ] && KUBECTL+=(--context "$KUBE_CONTEXT")
KUBECTL+=(--namespace "$NAMESPACE")

echo "Target: context=$(kubectl config current-context 2>/dev/null)${KUBE_CONTEXT:+ (override: $KUBE_CONTEXT)} namespace=$NAMESPACE"

"${KUBECTL[@]}" get namespace "$NAMESPACE" >/dev/null 2>&1 \
  || kubectl ${KUBE_CONTEXT:+--context "$KUBE_CONTEXT"} create namespace "$NAMESPACE"

VOLUME="dc-secrets-$$"
WORK="$(mktemp -d)"
cleanup() {
  docker volume rm -f "$VOLUME" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT

docker volume create "$VOLUME" >/dev/null
docker run --rm --user 0:0 \
  -v "$VOLUME":/out \
  -v "$REPO_ROOT/infra":/opt/infra:ro \
  -e DEV_INIT_OUT_HOST=/nonexistent \
  "$IMAGE" python /opt/infra/dev-init/generate.py >/dev/null
docker run --rm --user 0:0 -v "$VOLUME":/out "$IMAGE" tar -C /out -cf - . | tar -xf - -C "$WORK"
chmod -R u+rwX "$WORK"

exists() { "${KUBECTL[@]}" get secret "$1" >/dev/null 2>&1; }

create_from_dir() {
  local name="$1" dir="$2" hint="${3:-}"
  if exists "$name"; then echo "kept    secret/$name (already exists)${hint}"; return; fi
  "${KUBECTL[@]}" create secret generic "$name" --from-file="$WORK/$dir" >/dev/null
  echo "created secret/$name"
}

MAIL_KEYS_HINT="; to add the mail key pair to an existing release run scripts/add-mail-keys.sh"

mail_has_private_key() {
  "${KUBECTL[@]}" get secret dc-mail -o go-template='{{range $k, $v := .data}}{{$k}}{{"\n"}}{{end}}' 2>/dev/null \
    | grep -q '^mail_secret_private'
}

# The mail private key belongs with the public key in dc-identity: it goes into dc-mail only when
# this run creates dc-identity, so an older release never gets half of a new pair.
IDENTITY_CREATED=0
MAIL_KEYS_ADDED=()
if ! exists dc-identity; then
  IDENTITY_CREATED=1
  if exists dc-mail; then
    # dc-mail was made by hand (for example with only smtp_password). A private key already in it
    # cannot match the public key generated now, so stop before changing anything.
    if mail_has_private_key; then
      echo "ERROR: secret/dc-mail already holds a mail private key but secret/dc-identity does not exist. Restore dc-identity from your backup (it holds the matching public key) and run this script again. Nothing was changed." >&2
      exit 1
    fi
    # Add the generated private key and keep every other key. Server-side apply reads the manifest
    # from stdin and printf is a shell builtin, so the private key is on no command line.
    for key_file in "$WORK"/mail/mail_secret_private*.pem; do
      [ -f "$key_file" ] || continue
      key_name="$(basename "$key_file")"
      key_b64="$(base64 <"$key_file" | tr -d '\n')"
      if ! printf '{"apiVersion":"v1","kind":"Secret","metadata":{"name":"dc-mail","namespace":"%s"},"type":"Opaque","data":{"%s":"%s"}}' \
        "$NAMESPACE" "$key_name" "$key_b64" \
        | "${KUBECTL[@]}" apply --server-side --field-manager=create-secrets -f - >/dev/null; then
        echo "ERROR: could not add $key_name to secret/dc-mail. Nothing was changed." >&2
        exit 1
      fi
      key_b64=""
      MAIL_KEYS_ADDED+=("$key_name")
      echo "added   $key_name to secret/dc-mail (its other keys are kept)"
    done
  fi
fi
if [ "$IDENTITY_CREATED" = "1" ]; then
  if ! "${KUBECTL[@]}" create secret generic dc-identity --from-file="$WORK/identity" >/dev/null; then
    echo "ERROR: could not create secret/dc-identity." >&2
    for key_name in ${MAIL_KEYS_ADDED[@]+"${MAIL_KEYS_ADDED[@]}"}; do
      "${KUBECTL[@]}" patch secret dc-mail --type=json \
        -p "[{\"op\":\"remove\",\"path\":\"/data/$key_name\"}]" >/dev/null \
        || echo "ERROR: $key_name is still in secret/dc-mail. Remove that key by hand and run this script again." >&2
    done
    exit 1
  fi
  echo "created secret/dc-identity"
else
  echo "kept    secret/dc-identity (already exists)${MAIL_KEYS_HINT}"
fi
create_from_dir dc-contracts contracts
create_from_dir dc-validation validation
create_from_dir dc-audit audit
if [ "${SKIP_BUNDLED:-0}" != "1" ]; then
  create_from_dir dc-postgres postgres
  create_from_dir dc-nats nats
fi

if exists dc-gateway-tls; then
  echo "kept    secret/dc-gateway-tls (already exists)"
elif [ -n "${TLS_CERT:-}" ] && [ -n "${TLS_KEY:-}" ]; then
  "${KUBECTL[@]}" create secret tls dc-gateway-tls --cert="$TLS_CERT" --key="$TLS_KEY" >/dev/null
  echo "created secret/dc-gateway-tls (your certificate)"
else
  "${KUBECTL[@]}" create secret tls dc-gateway-tls \
    --cert="$WORK/traefik/tls.crt" --key="$WORK/traefik/tls.key" >/dev/null
  echo "created secret/dc-gateway-tls (self-signed development certificate for localhost)"
fi

# The mail Secret: the mail private key the generator made (mail/mail_secret_private_<kid>.pem),
# only when dc-identity was created with its public half above, and, when SMTP_PASSWORD is set,
# the relay password.
MAIL_ARGS=()
if [ "$IDENTITY_CREATED" = "1" ]; then
  for key_file in "$WORK"/mail/mail_secret_private*.pem; do
    [ -f "$key_file" ] && MAIL_ARGS+=(--from-file="$(basename "$key_file")=$key_file")
  done
fi
[ -n "${SMTP_PASSWORD:-}" ] && MAIL_ARGS+=(--from-literal=smtp_password="$SMTP_PASSWORD")
if [ "${#MAIL_KEYS_ADDED[@]}" -gt 0 ]; then
  : # dc-mail existed and got the private key above
elif exists dc-mail; then
  echo "kept    secret/dc-mail (already exists)${MAIL_KEYS_HINT}"
elif [ "${#MAIL_ARGS[@]}" -gt 0 ]; then
  "${KUBECTL[@]}" create secret generic dc-mail "${MAIL_ARGS[@]}" >/dev/null
  echo "created secret/dc-mail"
fi
if ! "${KUBECTL[@]}" get secret dc-mail -o go-template='{{range $k, $v := .data}}{{$k}}{{"\n"}}{{end}}' 2>/dev/null \
  | grep -q '^mail_secret_private'; then
  echo "note    secret/dc-mail has no mail private key: run scripts/add-mail-keys.sh to add the mail key pair"
fi

echo "Done. The admin's one-time bootstrap secret:"
echo "  kubectl ${KUBE_CONTEXT:+--context $KUBE_CONTEXT }-n $NAMESPACE get secret dc-identity -o jsonpath='{.data.bootstrap_admin_secret}' | base64 -d"
