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

cat > "$APP/Contents/MacOS/launch" <<LAUNCH
#!/bin/bash
# Starts Employment Blaster in the background and opens it in the browser.
DIR="$DIR"
cd "\$DIR" || { osascript -e 'display alert "Employment Blaster" message "The folder was moved or deleted. Run Install on Mac again from its new place."'; exit 1; }
PORT=8731; [ -f .port ] && PORT="\$(tr -dc 0-9 < .port)"
export EB_PORT="\$PORT"
# already running: just show it
if curl -s -o /dev/null "http://127.0.0.1:\$PORT/api/status" 2>/dev/null; then open "http://127.0.0.1:\$PORT"; exit 0; fi
./.venv/bin/pip install --quiet -r requirements.txt >> .app.log 2>&1
nohup ./.venv/bin/python app.py >> .app.log 2>&1 &
for i in \$(seq 1 60); do
  sleep 0.5
  if curl -s -o /dev/null "http://127.0.0.1:\$PORT/api/status" 2>/dev/null; then open "http://127.0.0.1:\$PORT"; exit 0; fi
done
osascript -e 'display alert "Employment Blaster could not start" message "Open the file .app.log in the app folder to see why."'
exit 1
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
