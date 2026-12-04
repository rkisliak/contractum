#!/usr/bin/env bash
# Combined SDK coverage, the single definition used locally and by the sdk-coverage job of ci.yml (D-48).
#
# The SDK coverage figure is the unit, the integration and the live runs measured together and
# combined: code that only the integration tests reach (the HTTP transport against the real
# server, the auth round trips) or only the live tests reach (the database adapters against real
# database containers) would otherwise read as uncovered. A unit-only figure is never the SDK
# figure, so this script labels every run and refuses to fall back silently.
#
# Every optional extra is installed first, and CONTRACTUM_REQUIRE_ALL_EXTRAS=1 makes a test that
# needs a missing driver fail instead of skipping. The live suite (tests/live) runs when Docker
# answers; it starts and removes its own database containers.
#
# Usage (from anywhere):
#   bash clients/python/scripts/combined_coverage.sh                        # what is available, labelled
#   bash clients/python/scripts/combined_coverage.sh --require-integration  # CI: exit 2 without a stack or Docker
#
# Environment for the integration run (all read by the integration tests, never printed here):
#   CONTRACTUM_IT_URL                    base URL of the running stack, for example https://localhost:8443
#   CONTRACTUM_IT_CA                     CA certificate file the stack's TLS certificate chains to
#   CONTRACTUM_IT_ADMIN_PASSWORD_FILE    file holding the bootstrap admin password
#
# Output: clients/python/coverage.xml with repository-root-relative file paths (for Sonar) and a
# final "coverage measured from: <label>" line, where the label is unit+integration+live,
# unit+integration, unit+live or unit only. Exit codes: 0 ok, 1 a test failed, coverage is below
# 98 percent or an XML path does not resolve, 2 integration was required but the stack or Docker
# was not available.
set -euo pipefail

require_integration=false
for arg in "$@"; do
  case "$arg" in
    --require-integration) require_integration=true ;;
    *)
      echo "unknown argument: $arg" >&2
      exit 2
      ;;
  esac
done

integration=false
if [ -n "${CONTRACTUM_IT_URL:-}" ]; then
  integration=true
elif [ "$require_integration" = true ]; then
  echo "--require-integration was passed but CONTRACTUM_IT_URL is not set: refusing to measure without integration" >&2
  exit 2
fi

live=false
if docker info >/dev/null 2>&1; then
  live=true
elif [ "$require_integration" = true ]; then
  echo "--require-integration was passed but Docker does not answer: refusing to measure without the live tests" >&2
  exit 2
fi

label="unit"
if [ "$integration" = true ]; then
  label="${label}+integration"
fi
if [ "$live" = true ]; then
  label="${label}+live"
fi
if [ "$label" = "unit" ]; then
  label="unit only"
fi

cd "$(git rev-parse --show-toplevel)/clients/python"

uv sync --frozen --all-extras
export CONTRACTUM_REQUIRE_ALL_EXTRAS=1
run=(uv run --frozen --all-extras)

"${run[@]}" coverage erase
"${run[@]}" coverage run -m pytest -m unit -q
if [ "$integration" = true ]; then
  "${run[@]}" coverage run -m pytest -m integration -q
fi
if [ "$live" = true ]; then
  CONTRACTUM_REQUIRE_DOCKER=1 "${run[@]}" coverage run -m pytest -m live -q
fi

# [tool.coverage.paths] folds subprocess and integration data recorded under other working
# directories onto src/contractum.
"${run[@]}" coverage combine -q
"${run[@]}" coverage report --fail-under=98
"${run[@]}" coverage xml -o coverage.xml
"${run[@]}" python scripts/coverage_xml_for_sonar.py coverage.xml

echo "coverage measured from: ${label}"
