#!/usr/bin/env bash
# Runs the tests on the local test database, one run at a time: every run rebuilds that database.
# From anywhere in the repository:
#   bash scripts/pt.sh                                  the whole suite
#   bash scripts/pt.sh tests/test_battles.py -k token   any pytest argument
# If another run is going, it waits for it (up to 9 minutes).
set -u
cd "$(dirname "$0")/.." || exit 2
mkdir -p .pytest_cache
LOCK=".pytest_cache/pt.lock"
waited=0
until mkdir "$LOCK" 2>/dev/null; do
  # A lock older than an hour was left by a run that crashed: take it over.
  if [ -n "$(find "$LOCK" -maxdepth 0 -mmin +60 2>/dev/null)" ]; then
    rmdir "$LOCK" 2>/dev/null
    continue
  fi
  if [ "$waited" -ge 540 ]; then
    echo "pt.sh: another run still holds $LOCK after 9 minutes; run me again." >&2
    exit 75
  fi
  sleep 5
  waited=$((waited + 5))
done
trap 'rmdir "$LOCK" 2>/dev/null' EXIT
PYTHON=".venv/Scripts/python"
[ -e "$PYTHON" ] || [ -e "$PYTHON.exe" ] || PYTHON=".venv/bin/python"
PASSWORD="$(docker exec campaign-test-pg printenv POSTGRES_PASSWORD)"
# The test data is thrown away: commits need not wait for the disk.
PGOPTIONS="-c synchronous_commit=off" \
  TEST_DATABASE_URL="postgresql://postgres:${PASSWORD}@localhost:55432/campaign_test" \
  PYTHONIOENCODING=utf-8 "$PYTHON" -m pytest "$@"
