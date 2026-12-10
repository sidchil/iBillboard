#!/bin/sh
# Builds the screen-mirroring helper next to this script. The host runs this itself when needed.
set -eu
cd "$(dirname "$0")"
xcrun swiftc -O -swift-version 5 -import-objc-header VirtualDisplay.h -target "$(uname -m)-apple-macos13.0" \
  -framework ScreenCaptureKit -framework CoreMedia -framework CoreVideo -framework CoreGraphics \
  main.swift -o ibb-mirror.new
codesign -s - -f ibb-mirror.new 2>/dev/null
mv ibb-mirror.new ibb-mirror
