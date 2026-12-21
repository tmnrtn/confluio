#!/usr/bin/env bash
# Runs the tests with coverage and sends the analysis, with that coverage, to the SonarQube
# server. The same script runs in CI (.github/workflows/sonarqube.yml) and locally.
# Expects the dev dependencies to be installed (pip install -e ".[dev]"); Qt runs headless.
#
# Reads SONAR_HOST_URL and SONAR_TOKEN from the environment. Locally they come from 1Password:
#   op run --env-file sonar.env -- scripts/sonar.sh
set -euo pipefail

for name in SONAR_HOST_URL SONAR_TOKEN; do
  if [[ -z "${!name:-}" ]]; then
    echo "$name is not set. Run this through 'op run --env-file sonar.env -- ...'." >&2
    exit 1
  fi
done

cd "$(dirname "$0")/.."

# The project's virtualenv when there is one, else whatever python is on the PATH (CI).
python="${PYTHON:-}"
if [[ -z "$python" ]]; then
  if [[ -x .venv/bin/python ]]; then python=.venv/bin/python; else python=python; fi
fi

# A stale report from an earlier run would be reported as this one's.
rm -f coverage.xml .coverage

# A failing test still lets the analysis through, so the server sees the code's issues; the
# script fails afterwards. PYTHONPATH=src measures this checkout, whatever is installed.
test_exit=0
QT_QPA_PLATFORM=offscreen PYTHONPATH=src "$python" -m pytest -q \
  --cov=confluio --cov-report=xml:coverage.xml || test_exit=$?

# Reads sonar-project.properties. The scanner fetches a Java runtime from the server.
npx --yes @sonar/scan@5

if (( test_exit )); then
  echo 'Tests failed.' >&2
  exit "$test_exit"
fi
