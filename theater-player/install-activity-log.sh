#!/bin/sh
set -eu

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
PYTHON_BIN="$(command -v python3)"
REPORT_DIR="$HOME/Documents/TheaterActivity"
PLIST="$HOME/Library/LaunchAgents/com.rgp.theater-activity-log.plist"

if [ -e "$PLIST" ]; then
    echo "Activity logger LaunchAgent already exists: $PLIST" >&2
    exit 1
fi
mkdir -p "$HOME/Library/LaunchAgents" "$REPORT_DIR"
chmod 700 "$REPORT_DIR"
"$PYTHON_BIN" - "$APP_DIR" "$REPORT_DIR" "$PLIST" <<'PY'
import os
import plistlib
import sys

app, reports, plist = sys.argv[1:]
agent = {
    "Label": "com.rgp.theater-activity-log",
    "ProgramArguments": [sys.executable, "-u", os.path.join(app, "activity_log.py")],
    "RunAtLoad": True,
    "KeepAlive": True,
    "StandardOutPath": os.path.join(reports, "logger.out.log"),
    "StandardErrorPath": os.path.join(reports, "logger.err.log"),
}
with open(plist, "xb") as output:
    plistlib.dump(agent, output)
PY

if ! launchctl bootstrap "gui/$(id -u)" "$PLIST"; then
    echo "Could not start the activity logger; inspect $PLIST before retrying." >&2
    exit 1
fi
echo "Started the independent activity logger."
echo "Daily reports: $REPORT_DIR"
