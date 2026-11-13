#!/bin/bash
# Uninstall the iOS ad-block DNS service (keeps the iOS profile unless removed manually).
#
#   ./uninstall.sh                 # stop service, remove LaunchAgent, keep data
#   ./uninstall.sh --purge         # also delete the install root
#   ./uninstall.sh --root <path>   # custom install root
#
set -u

ROOT="${ADBLOCK_ROOT:-$HOME/Library/Application Support/ios-adblock}"
PURGE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --root) ROOT="$2"; shift 2 ;;
    --purge) PURGE=1; shift ;;
    -h|--help) sed -n '2,8p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

ROOT="${ROOT/#\~/$HOME}"
if [ ! -d "$ROOT" ]; then
  echo "install root not found: $ROOT" >&2
  exit 1
fi

LABEL=$(python3 -c "import json;print(json.load(open('$ROOT/config.json')).get('launchagent_label','local.ios-adblock'))" 2>/dev/null || echo "local.ios-adblock")
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

echo "==> stopping LaunchAgent ($LABEL)"
launchctl bootout "gui/$(id -u)" "$PLIST" 2>/dev/null
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null
rm -f "$PLIST"

echo "==> stopping background supervisor (if any)"
if [ -f "$ROOT/state/supervisor.pid" ]; then
  kill "$(cat "$ROOT/state/supervisor.pid")" 2>/dev/null
  rm -f "$ROOT/state/supervisor.pid"
fi
if [ -f "$ROOT/state/children.json" ]; then
  python3 - "$ROOT/state/children.json" <<'PY' 2>/dev/null || true
import json, os, signal, sys
try:
    data = json.load(open(sys.argv[1]))
except Exception:
    sys.exit(0)
for name, pid in data.items():
    if not pid:
        continue
    try:
        os.kill(pid, signal.SIGTERM)
        print("killed", name, pid)
    except Exception:
        pass
PY
  rm -f "$ROOT/state/children.json"
fi

echo "==> done."
echo
echo "The DNS profile may still be installed on the iPhone. Remove it with:"
echo "  Settings > General > VPN & Device Management > (DNS profile) > Remove Profile"
echo "or, while the iPhone is connected:"
echo "  python3 \"$ROOT/scripts/install_profile.py\" --root \"$ROOT\" --remove <profile-id>"

if [ "$PURGE" -eq 1 ]; then
  case "$ROOT" in
    /|"$HOME") echo "refusing to purge $ROOT" >&2; exit 3 ;;
  esac
  if [ -f "$ROOT/config.json" ]; then
    echo "==> purging $ROOT"
    rm -rf "$ROOT"
    echo "purged."
  else
    echo "refusing to purge: $ROOT does not look like an install root (no config.json)" >&2
    exit 3
  fi
fi
