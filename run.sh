#!/usr/bin/env bash
# Start the business-trip app: travel requests and reimbursements (creates the virtualenv on first run).
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "Setting up .venv (first run)…"
  python3 -m venv .venv
fi
if ! cmp -s requirements.txt .venv/.installed-requirements 2>/dev/null; then
  .venv/bin/pip install -q --disable-pip-version-check -r requirements.txt
  cp requirements.txt .venv/.installed-requirements
fi
exec .venv/bin/python app.py "$@"
