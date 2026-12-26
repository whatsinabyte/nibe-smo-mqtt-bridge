#!/bin/bash
# Weekly dump check for launchd: download the controller's point list with the
# system curl, then let dev/dump-diff.py compare the file (--fresh).
#
# Why not let dump-diff.py fetch it: macOS blocks local-network access for a
# process tree that starts at the venv's Python when launchd runs it ("No route
# to host"), while a shell and the system curl get through.
#
# Needs NIBE_HOST and NIBE_USERNAME in the environment (see the plist example);
# the password comes from the Keychain (service nibe-bridge-dump), never from
# an argument.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$REPO/reference-dumps/weekly"
KEEP=8
FILE="$OUT/all_points_en_$(date +%Y-%m-%d).json"

notify() {
  osascript -e "display notification \"$1\" with title \"Nibe bridge dump check\"" >/dev/null 2>&1 || true
}
fail() {
  echo "Could not compare: $1" >&2
  notify "Could not fetch or read the controller dump"
  exit 2
}

: "${NIBE_HOST:?set NIBE_HOST}"
: "${NIBE_USERNAME:?set NIBE_USERNAME}"
mkdir -p "$OUT"

PASSWORD="$(security find-generic-password -a "$NIBE_USERNAME" -s nibe-bridge-dump -w 2>/dev/null)" ||
  fail "no Keychain entry nibe-bridge-dump for $NIBE_USERNAME"

# The login goes to curl on stdin so it never shows in the process list.
LOGIN="${NIBE_USERNAME}:${PASSWORD}"
LOGIN="${LOGIN//\\/\\\\}"
LOGIN="${LOGIN//\"/\\\"}"
printf 'user = "%s"\n' "$LOGIN" |
  /usr/bin/curl --silent --show-error --fail --insecure --max-time 60 --config - \
    --header "Accept-Language: en" \
    --output "$FILE.part" \
    "https://$NIBE_HOST:${NIBE_PORT:-8443}/api/v1/devices/0/points" ||
  {
    rm -f "$FILE.part"
    fail "curl could not fetch the point list"
  }
mv "$FILE.part" "$FILE"

# Keep the newest dumps only (BSD head has no negative counts: count by hand).
files=("$OUT"/all_points_en_*.json) # a glob sorts by name, so by date
excess=$((${#files[@]} - KEEP))
i=0
while [ "$i" -lt "$excess" ]; do
  rm -f "${files[$i]}"
  i=$((i + 1))
done

exec "$REPO/.venv-check/bin/python" "$REPO/dev/dump-diff.py" --fresh "$FILE"
