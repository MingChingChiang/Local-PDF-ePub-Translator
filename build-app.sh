#!/usr/bin/env bash
# 建立可雙擊的 macOS .app。不需要 Xcode，只需命令列工具。
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
NAME="Document Translator"          # .app 的檔名，保持 ASCII 比較安全
DISPLAY_NAME="文件翻譯器"            # Dock 與選單列顯示的名稱
APP="$SRC/dist/$NAME.app"
ID="local.document.translator"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

# ---- 應用程式圖示 ----
# iconutil 要求 PNG 帶 alpha 通道；sips 由 JPEG 轉出的 PNG 不帶，
# 所以用 Pillow 轉換。來源缺檔時只是沒有圖示，不該讓建置失敗。
# 優先用已經處理好的圖（去白邊、保留圓角與透明度）；
# 退回未處理的原圖時才需要程式自動裁切。
ICON_SRC=""
for cand in "$SRC/image.jpeg" "$SRC/APP_ICON.jpeg"; do
  [ -f "$cand" ] && { ICON_SRC="$cand"; break; }
done
if [ -n "$ICON_SRC" ] && [ -x "$SRC/.venv/bin/python" ]; then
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

# 圖片若已有透明邊（代表圓角與留白都處理過了），直接使用。
# 這時再裁切反而會切掉 macOS 遮罩需要的透明區域。
_alpha = img.getchannel("A")
if _alpha.getextrema()[0] < 10:
    pass                                  # 已處理好，原樣使用
else:
    img = _trim_margin(img)

for sz in (16, 32, 128, 256, 512):
    for scale, suffix in ((1, ""), (2, "@2x")):
        px = sz * scale
        img.resize((px, px), Image.LANCZOS).save(out / f"icon_{sz}x{sz}{suffix}.png", "PNG")
PYICON
  then
    if iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/AppIcon.icns" 2>/dev/null; then
      echo "==> 已套用圖示 $(basename "$ICON_SRC")"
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
  <key>CFBundleName</key><string>$DISPLAY_NAME</string>
  <key>CFBundleDisplayName</key><string>$DISPLAY_NAME</string>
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

if [ ! -x "$VENV" ]; then
  osascript -e 'display alert "尚未安裝環境" message "請先在專案目錄執行 ./setup.sh"'
  exit 1
fi

# 圖示路徑傳給 GUI：行程是 venv 的 python，不指定的話
# Dock 會顯示 Python 的火箭而不是這個 app 的圖示。
HERE="$(cd "$(dirname "$0")" && pwd)"
export DT_ICNS="$HERE/../Resources/AppIcon.icns"

# exec：讓視窗行程取代這個 shell，⌘Q 才會真的結束整個 app（含伺服器）
exec "$VENV" "$PROJECT/app/gui.py"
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
