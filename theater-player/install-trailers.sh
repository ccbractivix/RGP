#!/bin/sh
set -eu

APP_DIR="$(cd "$(dirname "$0")" && pwd)"

swiftc -parse-as-library -framework AVFoundation "$APP_DIR/media-duration.swift" -o "$APP_DIR/media-duration.new"
swiftc "$APP_DIR/playback-overlay.swift" -o "$APP_DIR/playback-overlay.new"
mv "$APP_DIR/media-duration.new" "$APP_DIR/media-duration"
mv "$APP_DIR/playback-overlay.new" "$APP_DIR/playback-overlay"

echo "Built media-duration and playback-overlay."
echo "Set trailers_folder, welcome_clips_folder, and overlay_display_name in config.json."
echo "Test display selection with: ./playback-overlay --list-displays"
