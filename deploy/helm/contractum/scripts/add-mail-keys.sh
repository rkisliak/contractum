#!/usr/bin/env bash
# Add the mail key pair to an existing release.
#
#   NAMESPACE=contractum KUBE_CONTEXT=my-cluster bash scripts/add-mail-keys.sh
#
# Identity seals the secrets an administrator enters in the Mail tab with a public key; only the mail
# service can open them, with the private key. This script creates one RSA-3072 pair and puts the
# public key into the identity Secret (mail_secret_public_key.pem) and the private key into the mail
# Secret (mail_secret_private_<kid>.pem). The key id in the file name is computed by the same code the
# services use, inside the identity image.
#
# It is safe to run again: when both keys exist it changes nothing, it never overwrites a key, and it
# stops when only one of the two exists, because a new key would not match the other half. It prints
# names only. The private key goes to the cluster through a pipe, never through a file or an argument.
#
# Optional environment:
#   NAMESPACE     target namespace (default contractum)
#   KUBE_CONTEXT  kubectl context to use instead of the current one
#   IMAGE         identity image that holds the generator (default contractum/identity:dev)
#   KEYGEN        a shell command that prints one line "<kid> <public key base64> <private key base64>"
#                 (each key is the base64 of its PEM). Replaces the Docker run; used by tests.
#   IDENTITY_SECRET_NAME, MAIL_SECRET_NAME   Secret names (default dc-identity and dc-mail)
set -euo pipefail

NAMESPACE="${NAMESPACE:-contractum}"
IMAGE="${IMAGE:-contractum/identity:dev}"
IDENTITY_SECRET_NAME="${IDENTITY_SECRET_NAME:-dc-identity}"
MAIL_SECRET_NAME="${MAIL_SECRET_NAME:-dc-mail}"
PUBLIC_KEY_NAME="mail_secret_public_key.pem"
KUBECTL=(kubectl)
[ -n "${KUBE_CONTEXT:-}" ] && KUBECTL+=(--context "$KUBE_CONTEXT")
KUBECTL+=(--namespace "$NAMESPACE")

echo "Target: context=$(kubectl config current-context 2>/dev/null)${KUBE_CONTEXT:+ (override: $KUBE_CONTEXT)} namespace=$NAMESPACE"

# Print the key names of a Secret (never the values). Fails when the Secret cannot be read; a Secret
# that does not exist prints nothing and succeeds, so a network error is never read as "absent".
secret_key_names() {
  local name="$1" err
  err="$(mktemp)"
  if "${KUBECTL[@]}" get secret "$name" -o go-template='{{range $k, $v := .data}}{{$k}}{{"\n"}}{{end}}' 2>"$err"; then
    rm -f "$err"
    return 0
  fi
  if grep -q "NotFound" "$err"; then
    rm -f "$err"
    return 0
  fi
  cat "$err" >&2
  rm -f "$err"
  return 1
}

secret_exists() { "${KUBECTL[@]}" get secret "$1" >/dev/null 2>&1; }

if ! secret_exists "$IDENTITY_SECRET_NAME"; then
  echo "ERROR: secret/$IDENTITY_SECRET_NAME does not exist in namespace $NAMESPACE. Run scripts/create-secrets.sh first." >&2
  exit 1
fi

identity_keys="$(secret_key_names "$IDENTITY_SECRET_NAME")"
mail_keys="$(secret_key_names "$MAIL_SECRET_NAME")"

has_public=0
has_private=0
grep -qx "$PUBLIC_KEY_NAME" <<<"$identity_keys" && has_public=1
grep -qE '^mail_secret_private.*\.pem$' <<<"$mail_keys" && has_private=1

if [ "$has_public" = 1 ] && [ "$has_private" = 1 ]; then
  echo "kept    mail key pair (secret/$IDENTITY_SECRET_NAME has $PUBLIC_KEY_NAME, secret/$MAIL_SECRET_NAME has a private key)"
  exit 0
fi
if [ "$has_public" != "$has_private" ]; then
  if [ "$has_public" = 1 ]; then
    echo "ERROR: secret/$IDENTITY_SECRET_NAME has $PUBLIC_KEY_NAME but secret/$MAIL_SECRET_NAME has no mail_secret_private_<kid>.pem." >&2
  else
    echo "ERROR: secret/$MAIL_SECRET_NAME has a mail private key but secret/$IDENTITY_SECRET_NAME has no $PUBLIC_KEY_NAME." >&2
  fi
  echo "A new key pair would not match the half that exists, so nothing was written." >&2
  echo "Restore the missing half from your backup, or remove the lone half and run this script again." >&2
  exit 1
fi

default_keygen() {
  docker run --rm "$IMAGE" python -c '
import base64
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from dc_core.secret_box import kid_of

key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
public = key.public_key()
pem_public = public.public_bytes(
    serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
)
pem_private = key.private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
)
b64 = lambda data: base64.b64encode(data).decode("ascii")
print(kid_of(public), b64(pem_public), b64(pem_private))
'
}

# The generator output stays in shell variables: no temporary file holds the private key.
if [ -n "${KEYGEN:-}" ]; then
  generated="$(bash -c "$KEYGEN")"
else
  generated="$(default_keygen)"
fi
# Split with parameter expansion: a here-string would put the private key in a temporary file.
KID="${generated%% *}"
rest="${generated#* }"
PUBLIC_B64="${rest%% *}"
PRIVATE_B64="${rest#* }"
generated=""
rest=""
if ! [[ "$KID" =~ ^[0-9a-f]{16}$ ]] || [ -z "${PUBLIC_B64:-}" ] || [ -z "${PRIVATE_B64:-}" ]; then
  echo "ERROR: the key generator did not return a key id and two keys." >&2
  exit 1
fi
PRIVATE_NAME="mail_secret_private_${KID}.pem"

# Server-side apply adds one key to the mail Secret (or creates it) and leaves every other key,
# such as smtp_password, alone. The manifest goes through stdin: printf is a shell builtin, so the
# private key is on no command line.
if ! printf '{"apiVersion":"v1","kind":"Secret","metadata":{"name":"%s","namespace":"%s"},"type":"Opaque","data":{"%s":"%s"}}' \
  "$MAIL_SECRET_NAME" "$NAMESPACE" "$PRIVATE_NAME" "$PRIVATE_B64" \
  | "${KUBECTL[@]}" apply --server-side --field-manager=add-mail-keys -f - >/dev/null; then
  echo "ERROR: could not write $PRIVATE_NAME to secret/$MAIL_SECRET_NAME. Nothing was changed." >&2
  exit 1
fi
echo "added   $PRIVATE_NAME to secret/$MAIL_SECRET_NAME"

if ! "${KUBECTL[@]}" patch secret "$IDENTITY_SECRET_NAME" --type=merge \
  -p "{\"data\":{\"$PUBLIC_KEY_NAME\":\"$PUBLIC_B64\"}}" >/dev/null; then
  echo "ERROR: could not write $PUBLIC_KEY_NAME to secret/$IDENTITY_SECRET_NAME; removing $PRIVATE_NAME again." >&2
  if ! "${KUBECTL[@]}" patch secret "$MAIL_SECRET_NAME" --type=json \
    -p "[{\"op\":\"remove\",\"path\":\"/data/$PRIVATE_NAME\"}]" >/dev/null; then
    echo "ERROR: $PRIVATE_NAME is still in secret/$MAIL_SECRET_NAME. Remove that key by hand and run this script again." >&2
  fi
  exit 1
fi
echo "added   $PUBLIC_KEY_NAME to secret/$IDENTITY_SECRET_NAME"

echo "Done. The pods read the new files after the kubelet refreshes the mounted Secrets (about a minute);"
echo "no restart is needed. Keep a backup of secret/$MAIL_SECRET_NAME: a database restored without its"
echo "private key cannot open the stored mail secrets, and an administrator must enter them again."
