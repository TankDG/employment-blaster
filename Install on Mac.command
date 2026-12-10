#!/bin/bash
# Employment Blaster: one-time install on macOS.
# Builds the Python environment in this folder and puts an app icon on
# your Desktop. After this, start it from the icon like any other app.
cd "$(dirname "$0")" || exit 1
DIR="$(pwd)"
echo "Installing Employment Blaster from: $DIR"

PY="$(command -v python3)"
if [ -z "$PY" ]; then
  echo "Python 3 is not installed. Get it from https://www.python.org/downloads/ and run this again."
  read -r -p "Press Enter to close." _; exit 1
fi

echo "1/3  Python environment (about a minute the first time)"
[ -x ".venv/bin/python" ] || "$PY" -m venv .venv || { echo "Could not create the environment."; read -r _; exit 1; }
./.venv/bin/pip install --quiet --upgrade pip
./.venv/bin/pip install --quiet -r requirements.txt || { echo "Installing the packages failed. See the lines above."; read -r _; exit 1; }

echo "2/3  Desktop icon"
APP="$HOME/Desktop/Employment Blaster.app"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Employment Blaster</string>
  <key>CFBundleDisplayName</key><string>Employment Blaster</string>
  <key>CFBundleIdentifier</key><string>local.employmentblaster.app</string>
  <key>CFBundleVersion</key><string>1.0</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>launch</string>
  <key>CFBundleIconFile</key><string>icon</string>
  <key>LSUIElement</key><true/>
  <key>NSHighResolutionCapable</key><true/>
</dict></plist>
PLIST

# icon.png -> icon.icns
ICONSET="$(mktemp -d)/icon.iconset"; mkdir -p "$ICONSET"
for s in 16 32 128 256 512; do
  sips -z $s $s assets/icon.png --out "$ICONSET/icon_${s}x${s}.png" >/dev/null 2>&1
  d=$((s*2)); sips -z $d $d assets/icon.png --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null 2>&1
done
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/icon.icns" 2>/dev/null

PORT=8731; [ -f .port ] && PORT="$(tr -dc 0-9 < .port)"; [ -n "$PORT" ] || PORT=8731
cat > "$APP/Contents/MacOS/launch" <<LAUNCH
#!/bin/bash
# Starts Employment Blaster in the background. The app opens its own page in
# the browser once it is up, so this script can finish straight away.
# The folder and port are written in at install time: macOS does not always
# let a Desktop icon read files in your folders.
DIR="$DIR"
PORT=$PORT
if curl -s -o /dev/null --max-time 2 "http://127.0.0.1:\$PORT/api/status" 2>/dev/null; then
  open "http://127.0.0.1:\$PORT"      # already running: just show it
  exit 0
fi
cd "\$DIR" 2>/dev/null || { osascript -e 'display alert "Employment Blaster" message "The app folder was moved or deleted. Run Install on Mac again from its new place."'; exit 1; }
EB_PORT="\$PORT" EB_OPEN_BROWSER=1 nohup "\$DIR/.venv/bin/python" "\$DIR/app.py" >> "\$DIR/.app.log" 2>&1 &
exit 0
LAUNCH
chmod +x "$APP/Contents/MacOS/launch"
touch "$APP"

# Connect the assistants that are installed, so they see the app's tools.
if command -v codex >/dev/null 2>&1; then
  codex mcp add employment-blaster -- "$DIR/.venv/bin/python" "$DIR/mcp_server.py" >/dev/null 2>&1 \
    && echo "     Connected to ChatGPT / Codex"
fi
if command -v claude >/dev/null 2>&1; then
  claude mcp add --scope user employment-blaster -- "$DIR/.venv/bin/python" "$DIR/mcp_server.py" >/dev/null 2>&1 \
    && echo "     Connected to Claude Code"
fi

echo "3/3  Starting"
open "$APP"
echo
echo "Done. Employment Blaster is on your Desktop. To stop it, press Quit in the app."
sleep 2
