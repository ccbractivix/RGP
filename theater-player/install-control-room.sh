#!/bin/sh
set -eu

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
swiftc "$APP_DIR/control-room.swift" -o "$APP_DIR/control-room.new"
mv "$APP_DIR/control-room.new" "$APP_DIR/control-room"
echo "Built control-room. No service or configuration was changed."
echo "Preview: ./control-room --test 'EXACT CONTROL-ROOM DISPLAY NAME'"
