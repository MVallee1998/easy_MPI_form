#!/usr/bin/env bash
# Start the business-trip app: travel requests and reimbursements (creates the virtualenv on first run).
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "Setting up .venv (first run)…"
  python3 -m venv .venv
fi
stamp=.venv/.installed-requirements  # a copy of requirements.txt, dated by the last install or update
pip=(.venv/bin/pip install -q --disable-pip-version-check --upgrade -r requirements.txt)
if ! cmp -s requirements.txt "$stamp" 2>/dev/null; then
  "${pip[@]}"  # first run, or new requirements: the app can't start without them
  cp requirements.txt "$stamp"
elif [ -n "$(find "$stamp" -mtime +6)" ] &&
     .venv/bin/pip index versions pymupdf --retries 0 --timeout 5 --disable-pip-version-check >/dev/null 2>&1; then
  # once a week, when the package index answers (pip itself can't tell offline from up to date):
  # security fixes in the PDF and image libraries, which read receipts from anywhere
  echo "Updating libraries…"
  if "${pip[@]}"; then
    cp requirements.txt "$stamp"
  else
    echo "Could not update the libraries. Starting with the installed ones." >&2
  fi
fi
exec .venv/bin/python app.py "$@"
