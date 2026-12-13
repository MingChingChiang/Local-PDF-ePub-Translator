#!/usr/bin/env bash
# 建立可雙擊的 macOS .app。不需要 Xcode，只需命令列工具。
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
NAME="Document Translator"
APP="$SRC/dist/$NAME.app"
ID="local.document.translator"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>$NAME</string>
  <key>CFBundleDisplayName</key><string>$NAME</string>
  <key>CFBundleIdentifier</key><string>$ID</string>
  <key>CFBundleExecutable</key><string>launch</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>0.1.0</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSMinimumSystemVersion</key><string>12.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <!-- LSUIElement=0：要有 Dock 圖示，使用者才知道它在跑 -->
  <key>LSUIElement</key><false/>
</dict></plist>
PLIST

# 啟動器：開伺服器，再用預設瀏覽器開啟介面
cat > "$APP/Contents/MacOS/launch" <<'LAUNCH'
#!/bin/bash
# 由 .app 雙擊啟動。專案目錄寫在下一行（建置時填入）。
PROJECT="__PROJECT__"
VENV="$PROJECT/.venv/bin/python"
LOG="$HOME/Library/Logs/DocumentTranslator.log"
mkdir -p "$(dirname "$LOG")"

if [ ! -x "$VENV" ]; then
  osascript -e 'display alert "找不到 Python 環境" message "請先在專案目錄執行 ./setup.sh" as critical'
  exit 1
fi

# 啟動伺服器（只啟動一次），它會把網址印到 log
: > "$LOG.url"
"$VENV" "$PROJECT/app/server.py" > "$LOG.url" 2>>"$LOG" &
SERVER_PID=$!
echo "$SERVER_PID" > /tmp/doctrans.pid

# 等伺服器印出網址（最多 15 秒）
URL=""
for _ in $(seq 1 60); do
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then break; fi
  URL=$(grep -m1 -o 'http://127.0.0.1:[0-9]*/?token=[A-Za-z0-9_-]*' "$LOG.url" || true)
  [ -n "$URL" ] && break
  sleep 0.25
done

if [ -z "$URL" ]; then
  osascript -e 'display alert "啟動失敗" message "請查看 ~/Library/Logs/DocumentTranslator.log" as critical'
  kill "$SERVER_PID" 2>/dev/null
  exit 1
fi

cat "$LOG.url" >> "$LOG"
open "$URL"
# 伺服器結束時 app 才結束
wait "$SERVER_PID"
LAUNCH

# 把專案路徑寫進啟動器
/usr/bin/sed -i '' "s|__PROJECT__|$SRC|g" "$APP/Contents/MacOS/launch"
chmod +x "$APP/Contents/MacOS/launch"

# ad-hoc 簽署（命令列工具即可，不需要 Xcode 或 Apple ID）
codesign --force --deep -s - "$APP"
codesign -dv "$APP" 2>&1 | head -3

echo
echo "==> 已建立：$APP"
echo "    雙擊即可啟動。要放到應用程式資料夾："
echo "    cp -R \"$APP\" /Applications/"
