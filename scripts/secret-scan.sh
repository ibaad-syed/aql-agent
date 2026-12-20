#!/usr/bin/env bash
# Run before every push: fails on secrets or on private data (memory, journals, people, state) in the commits
# that would be pushed or in the files staged now. `scripts/secret-scan.sh [<range>]` (default: @{u}..HEAD, or all).
# Extra private words to refuse (company or team names, emails) go one per line in ~/.config/aql/secret-scan-words,
# outside the repo so the list itself stays private.
set -uo pipefail
cd "$(dirname "$0")/.."
range="${1:-}"
if [ -z "$range" ]; then range="$(git rev-parse --abbrev-ref @{u} >/dev/null 2>&1 && echo '@{u}..HEAD' || echo HEAD)"; fi
fail=0
files=$( (git diff --name-only $range 2>/dev/null; git diff --cached --name-only) | sort -u)
[ "$range" = HEAD ] && files=$( (git ls-files; git diff --cached --name-only) | sort -u)

# 1. private paths never belong in the repo
bad=$(echo "$files" | grep -E '^(memory/|people/|state/|files/|SOUL\.md$|\.env$|admins\.json$|sessions\.json$|.*\.log$)' || true)
if [ -n "$bad" ]; then echo "PRIVATE FILES in the push:"; echo "$bad"; fail=1; fi

# 2. secret patterns in the content being pushed
content=$( (git diff $range 2>/dev/null; git diff --cached) | grep '^+' || true)
[ "$range" = HEAD ] && content=$(git grep -I -h -e '' HEAD -- . 2>/dev/null)
pat='xox[abprs]-[0-9A-Za-z-]{10,}|xapp-[0-9]-[A-Za-z0-9-]{10,}|sk-ant-[A-Za-z0-9_-]{20,}|sk-[A-Za-z0-9]{32,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}|-----BEGIN [A-Z ]*PRIVATE KEY-----|hooks\.slack\.com/services/'
hits=$(echo "$content" | grep -E -o "$pat" | sort -u)
if [ -n "$hits" ]; then echo "SECRETS in the push:"; echo "$hits" | sed -E 's/(.{8}).*/\1…/'; fail=1; fi

# 3. Slack member ids are config, not code (except in docs as obvious examples)
ids=$(echo "$content" | grep -E -o '\bU0[A-Z0-9]{8,}\b' | sort -u)
if [ -n "$ids" ]; then echo "SLACK USER IDS in the push (put them in .env):"; echo "$ids"; fail=1; fi

# 4. the owner's private words (company/team names, emails), kept outside the repo
words="${HOME}/.config/aql/secret-scan-words"
if [ -f "$words" ]; then
  w=$(echo "$content" | grep -i -o -F -f "$words" | sort -u)
  if [ -n "$w" ]; then echo "PRIVATE WORDS in the push:"; echo "$w"; fail=1; fi
fi

# 4b. author and committer names/emails of the pushed commits, against the same words
if [ -f "$words" ] && [ "$range" != HEAD ]; then
  who=$(git log --format='%an <%ae>%n%cn <%ce>' $range 2>/dev/null | grep -i -F -f "$words" | sort -u)
  if [ -n "$who" ]; then echo "PRIVATE WORDS in commit authors:"; echo "$who"; fail=1; fi
fi

# 5. gitleaks too, when installed
if command -v gitleaks >/dev/null; then gitleaks git --no-banner --log-opts="$range" . || fail=1; fi

[ $fail = 0 ] && echo "secret scan: clean ($range)"
exit $fail
