#!/usr/bin/env bash
# Wheel-only install gate for the live database extras of the contractum SDK, the single
# definition used locally and by the sdk-extras job of .github/workflows/sdk.yml.
#
# For every supported Python (3.11 to 3.14) and every database extra (postgres, databricks,
# snowflake, sqlserver) it resolves the extra with `uv pip compile --no-build`, so an extra that
# would need a compiler on some Python fails here and not on a user's machine. The resolution is
# for the platform the script runs on (Linux in CI).
#
# Python 3.15 is outside the supported range. The Databricks connector cannot install there yet
# (lz4 ships no 3.15 wheel), so on 3.15 the script expects postgres, snowflake and sqlserver to
# resolve and databricks to fail. When databricks starts resolving on 3.15 the script fails on
# purpose: that is the moment to lift the 3.15 block on purpose, not by accident.
#
# It then checks that the pyarrow version in uv.lock satisfies every extra (all four drivers need
# pyarrow, and the lock holds one version for all of them), and finally `uv lock --check`.
#
# Usage (from anywhere, needs uv and network access to the package index):
#   bash clients/python/scripts/check_extras.sh
#
# Output: one "ok" or "FAIL" line per combination and a summary. Exit codes: 0 every combination
# behaves as expected, 1 at least one does not.
set -euo pipefail

cd "$(dirname "$0")/.."

PYTHONS=(3.11 3.12 3.13 3.14)
EXTRAS=(postgres databricks snowflake sqlserver)
# On 3.15 these resolve; databricks is expected to fail (no lz4 wheel yet).
PY_NEXT=3.15
NEXT_PASS=(postgres snowflake sqlserver)
NEXT_FAIL=databricks

failures=()
checked=0

compile() {
  # compile EXTRA PYTHON [extra uv arguments...]
  local extra=$1 py=$2
  shift 2
  uv pip compile pyproject.toml --extra "$extra" --python-version "$py" --no-build -q \
    -o /dev/null "$@" >/dev/null 2>&1
}

record() {
  # record RESULT LABEL: print one line, remember failures
  checked=$((checked + 1))
  if [ "$1" = ok ]; then
    echo "ok    $2"
  else
    echo "FAIL  $2"
    failures+=("$2")
  fi
}

echo "== wheel-only resolution per extra and Python"
for py in "${PYTHONS[@]}"; do
  for extra in "${EXTRAS[@]}"; do
    if compile "$extra" "$py"; then
      record ok "$extra on Python $py"
    else
      record fail "$extra on Python $py"
    fi
  done
done

echo "== Python $PY_NEXT (outside the supported range)"
for extra in "${NEXT_PASS[@]}"; do
  if compile "$extra" "$PY_NEXT"; then
    record ok "$extra on Python $PY_NEXT"
  else
    record fail "$extra on Python $PY_NEXT"
  fi
done
if compile "$NEXT_FAIL" "$PY_NEXT"; then
  echo "databricks now installs on $PY_NEXT: lift the D-10 block"
  record fail "$NEXT_FAIL on Python $PY_NEXT resolves, expected to fail"
else
  record ok "$NEXT_FAIL on Python $PY_NEXT fails as expected"
fi

echo "== locked pyarrow satisfies every extra"
pyarrow=$(awk '/^name = "pyarrow"$/ { getline; gsub(/^version = "|"$/, ""); print; exit }' uv.lock)
if [ -z "$pyarrow" ]; then
  record fail "pyarrow version not found in uv.lock"
else
  constraints=$(mktemp)
  trap 'rm -f "$constraints"' EXIT
  echo "pyarrow==$pyarrow" >"$constraints"
  for py in "${PYTHONS[@]}"; do
    for extra in "${EXTRAS[@]}"; do
      if compile "$extra" "$py" --constraint "$constraints"; then
        record ok "$extra on Python $py with pyarrow==$pyarrow"
      else
        record fail "$extra on Python $py with pyarrow==$pyarrow"
      fi
    done
  done
fi

echo "== uv lock --check"
if uv lock --check -q >/dev/null 2>&1; then
  record ok "uv.lock is up to date"
else
  record fail "uv.lock is not up to date (uv lock --check)"
fi

echo "== summary: $checked checks, ${#failures[@]} failed"
if [ "${#failures[@]}" -gt 0 ]; then
  for f in "${failures[@]}"; do
    echo "FAIL  $f"
  done
  exit 1
fi
