#!/bin/sh
set -eu

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
APP="$APP_DIR/Theater Camera.app"
mkdir -p "$APP/Contents/MacOS"
swiftc "$APP_DIR/camera-capture.swift" -o "$APP/Contents/MacOS/camera-capture.new"
cat > "$APP/Contents/Info.plist.new" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>com.rgp.theater-camera</string>
  <key>CFBundleExecutable</key><string>camera-capture</string>
  <key>CFBundleName</key><string>Theater Camera</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>NSCameraUsageDescription</key><string>The theater captures periodic still images during movies.</string>
</dict></plist>
PLIST
mv "$APP/Contents/MacOS/camera-capture.new" "$APP/Contents/MacOS/camera-capture"
mv "$APP/Contents/Info.plist.new" "$APP/Contents/Info.plist"
echo "Built Theater Camera.app. Camera access and capture require supervised Mac testing."
