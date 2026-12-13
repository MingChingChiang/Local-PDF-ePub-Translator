#!/usr/bin/env bash
# 建立可雙擊的 macOS .app。不需要 Xcode，只需命令列工具。
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
NAME="Document Translator"
APP="$SRC/dist/$NAME.app"
ID="local.document.translator"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

# ---- 應用程式圖示 ----
# iconutil 要求 PNG 帶 alpha 通道；sips 由 JPEG 轉出的 PNG 不帶，
# 所以用 Pillow 轉換。來源缺檔時只是沒有圖示，不該讓建置失敗。
ICON_SRC="$SRC/APP_ICON.jpeg"
if [ -f "$ICON_SRC" ] && [ -x "$SRC/.venv/bin/python" ]; then
  ICONSET="$(mktemp -d)/AppIcon.iconset"
  mkdir -p "$ICONSET"
  if "$SRC/.venv/bin/python" - "$ICON_SRC" "$ICONSET" <<'PYICON'
import sys, pathlib
try:
    from PIL import Image
except ImportError:
    sys.exit(1)
src, out = sys.argv[1], pathlib.Path(sys.argv[2])
img = Image.open(src).convert("RGBA")

# 裁掉外圈留白：macOS 自己會套圓角遮罩，留白會讓圖示在 Dock 裡
# 比其他 app 小一圈，還會出現雙重圓角。
# 用「飽和度」找出真正的彩色圖案範圍——不能用亮度，因為圖案外圍
# 常有一圈很淡的灰藍陰影，用亮度門檻會把陰影也算進去而裁歪。
def _trim_margin(im, sat_thresh=40):
    w, h = im.size
    mask = im.convert("RGB").convert("HSV").getchannel("S")
    bbox = mask.point(lambda v: 255 if v > sat_thresh else 0).getbbox()
    if not bbox:
        return im
    l, t, r, b = bbox
    if (r - l) < w * 0.3 or (b - t) < h * 0.3:
        return im                       # 偵測結果不合理就別亂裁
    # 裁成正方形並以圖案中心對齊，避免變形或偏移
    side = max(r - l, b - t)
    cx, cy = (l + r) // 2, (t + b) // 2
    x0 = max(0, min(w - side, cx - side // 2))
    y0 = max(0, min(h - side, cy - side // 2))
    return im.crop((x0, y0, x0 + side, y0 + side))

img = _trim_margin(img)

for sz in (16, 32, 128, 256, 512):
    for scale, suffix in ((1, ""), (2, "@2x")):
        px = sz * scale
        img.resize((px, px), Image.LANCZOS).save(out / f"icon_{sz}x{sz}{suffix}.png", "PNG")
PYICON
  then
    if iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/AppIcon.icns" 2>/dev/null; then
      echo "==> 已套用圖示 APP_ICON.jpeg"
    else
      echo "==> 圖示轉換失敗，略過（app 仍可使用）"
    fi
  else
    echo "==> 缺少 Pillow，略過圖示（pip install pillow 可啟用）"
  fi
  rm -rf "$(dirname "$ICONSET")"
fi

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>$NAME</string>
  <key>CFBundleDisplayName</key><string>$NAME</string>
  <key>CFBundleIdentifier</key><string>$ID</string>
  <key>CFBundleExecutable</key><string>launch</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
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
