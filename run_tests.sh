#!/usr/bin/env bash
# Run the test suite against the installed Hermes checkout.
#
#   ./run_tests.sh                 # everything, including the two real-agent end-to-end tests
#   ./run_tests.sh -k "d1_ or d4_" # any pytest arguments pass through
#   ./run_tests.sh --e2e active 600   # run tests/e2e_wire.py directly and print its wire report
#
# Environment overrides:
#   HERMES_AGENT_ROOT  Hermes checkout (default ~/.hermes/hermes-agent)
#   HERMES_SITE        site-packages of the Hermes runtime (default: newest under ~/.hermes/installs)
#   HERMES_TEST_PYTHON a Python 3.14 that has pytest (default ~/Projects/ctx-hop/.venv-test/bin/python)
#
# Nothing here reads or writes the live Hermes home: HERMES_HOME is unset and every test builds its own
# scratch home under pytest's tmp directory.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${HERMES_AGENT_ROOT:-$HOME/.hermes/hermes-agent}"
PY="${HERMES_TEST_PYTHON:-$HOME/Projects/ctx-hop/.venv-test/bin/python}"

if [[ -z "${HERMES_SITE:-}" ]]; then
  HERMES_SITE="$(ls -dt "$HOME"/.hermes/installs/*/environments/*/venv/lib/python*/site-packages 2>/dev/null | head -n 1 || true)"
fi
if [[ -z "${HERMES_SITE:-}" || ! -d "$HERMES_SITE" ]]; then
  echo "Error: no Hermes site-packages found; set HERMES_SITE" >&2
  exit 2
fi
if [[ ! -x "$PY" ]]; then
  echo "Error: $PY is not executable; set HERMES_TEST_PYTHON to a Python with pytest" >&2
  exit 2
fi

cd "$SCRIPT_DIR"
unset HERMES_HOME
export HERMES_AGENT_ROOT="$ROOT"
export PYTHONPATH="$ROOT:$HERMES_SITE"
export HERMES_DISABLE_LAZY_INSTALLS=1

echo "hermes checkout : $ROOT ($(git -C "$ROOT" describe --tags --always 2>/dev/null || echo unknown))"
echo "site-packages   : $HERMES_SITE"
echo "python          : $("$PY" -c 'import sys; print(sys.version.split()[0])')"

if [[ "${1:-}" == "--e2e" ]]; then
  shift
  SCRATCH="$(mktemp -d "${TMPDIR:-/tmp}/local-attention-layer-e2e.XXXXXX")"
  echo "scratch         : $SCRATCH"
  exec "$PY" tests/e2e_wire.py "$SCRATCH" "$@"
fi

exec "$PY" -m pytest --rootdir=tests -p no:cacheprovider tests "$@"
