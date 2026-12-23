#!/bin/sh
set -eu

if [ "$#" -ne 1 ] || [ -z "$1" ]; then
  echo "Usage: sh install-lightning.sh 'EXACT DISPLAY NAME'" >&2
  exit 1
fi

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
LABEL="com.rgp.theater-lightning"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
PYTHON_BIN="$(command -v python3)"

mkdir -p "$HOME/Library/LaunchAgents" "$APP_DIR/logs"
swiftc "$APP_DIR/lightning-overlay.swift" -o "$APP_DIR/lightning-overlay.new"
mv "$APP_DIR/lightning-overlay.new" "$APP_DIR/lightning-overlay"

"$PYTHON_BIN" - "$LABEL" "$APP_DIR" "$PLIST" "$1" <<'PY'
import os
import plistlib
import sys

label, app_dir, plist, display_name = sys.argv[1:]
config = {
    "Label": label,
    "ProgramArguments": [os.path.join(app_dir, "lightning-overlay"),
                         "https://amenities-web.onrender.com/api/lightning-activation",
                         display_name],
    "WorkingDirectory": app_dir,
    "RunAtLoad": True,
    "KeepAlive": True,
    "StandardOutPath": os.path.join(app_dir, "logs", "lightning.out.log"),
    "StandardErrorPath": os.path.join(app_dir, "logs", "lightning.err.log"),
}
with open(plist, "wb") as output:
    plistlib.dump(config, output)
PY

echo "Installed $PLIST. The overlay has not been started."
echo "Test display selection first; see the operations manual."
