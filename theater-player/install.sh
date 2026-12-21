#!/bin/sh
set -eu

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
LABEL="com.rgp.theater-player"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
PYTHON_BIN="$(command -v python3)"
"$PYTHON_BIN" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else "Python 3.9 or newer is required")'

mkdir -p "$HOME/Library/LaunchAgents"
mkdir -p "$APP_DIR/logs"

if [ ! -f "$APP_DIR/config.json" ]; then
  cp "$APP_DIR/config.example.json" "$APP_DIR/config.json"
  echo "Created $APP_DIR/config.json"
  echo "Edit config.json before starting the service."
fi

"$PYTHON_BIN" - "$LABEL" "$APP_DIR" "$PLIST" <<'PY'
import os
import plistlib
import sys

label, app_dir, plist = sys.argv[1:]
config = {
    "Label": label,
    "ProgramArguments": [sys.executable, "-u", os.path.join(app_dir, "theater_player.py"),
                         "--config", os.path.join(app_dir, "config.json")],
    "WorkingDirectory": app_dir,
    "ProcessType": "Interactive",
    "RunAtLoad": True,
    "KeepAlive": True,
    "StandardOutPath": os.path.join(app_dir, "logs", "launchd.out.log"),
    "StandardErrorPath": os.path.join(app_dir, "logs", "launchd.err.log"),
}
with open(plist, "wb") as output:
    plistlib.dump(config, output)
PY

echo "Installed $PLIST"
echo "Next: edit $APP_DIR/config.json, then run ./start.sh"
