#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

TARGET="/Applications/TrofeoGlance"
echo "Installing Trofeo Glance to $TARGET ..."
mkdir -p "$TARGET"
cp -R TrofeoGlanceStudio.app "$TARGET/"
cp TrofeoGlanceDaemon "$TARGET/"
chmod +x "$TARGET/TrofeoGlanceDaemon"

PLIST="$HOME/Library/LaunchAgents/com.trofeoglance.daemon.plist"
mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.trofeoglance.daemon</string>
  <key>ProgramArguments</key><array><string>$TARGET/TrofeoGlanceDaemon</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
</dict>
</plist>
EOF

launchctl unload "$PLIST" 2>/dev/null || true
launchctl load "$PLIST"
open "$TARGET/TrofeoGlanceStudio.app"
echo "Installed and started! You can close this window."
