#!/usr/bin/env bash
# 打包成「自給自足」的 .app，可以放進 /Applications，不再依賴專案資料夾。
#
# 與 build-app.sh 的差別：
#   build-app.sh   開發用。.app 只是外殼，執行的是專案資料夾裡的程式碼與 .venv。
#   package-app.sh 發佈用。Python、相依套件、程式碼全部複製進 .app 裡。
#
# Python 用 uv 下載的 python-build-standalone：它用 @executable_path 載入
# libpython，可以整個搬到別的位置。不能直接放 venv 進去——venv 的
# pyvenv.cfg 寫死了 Python 的絕對路徑。
#
# 程式碼更新後要重新執行本腳本，再把新的 .app 拷貝到 /Applications。
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
NAME="Document Translator"
DISPLAY_NAME="文件翻譯器"
OUT="$SRC/dist/release"
APP="$OUT/$NAME.app"
RES="$APP/Contents/Resources"

VENV_CFG="$SRC/.venv/pyvenv.cfg"
[ -f "$VENV_CFG" ] || { echo "找不到 .venv，請先執行 ./setup.sh"; exit 1; }
PY_HOME="$(awk -F' = ' '/^home/{print $2}' "$VENV_CFG")"
PY_ROOT="$(cd "$PY_HOME/.." && pwd -P)"          # 解開 uv 的符號連結，取得實體目錄
PY_VER="$("$PY_ROOT/bin/python3" -c 'import sys;print(f"{sys.version_info[0]}.{sys.version_info[1]}")')"
SITE_SRC="$SRC/.venv/lib/python$PY_VER/site-packages"

# 確認這個 Python 真的可以搬移（libpython 以 @executable_path 載入）
if ! otool -L "$PY_ROOT/bin/python$PY_VER" | grep -q "@executable_path/../lib/libpython"; then
  echo "這個 Python 不是可搬移的版本，無法打包：$PY_ROOT"; exit 1
fi

# 1. 先用 build-app.sh 產生圖示與 Info.plist（同一份邏輯，不重複維護）
"$SRC/build-app.sh" >/dev/null
rm -rf "$APP"; mkdir -p "$OUT"
ditto "$SRC/dist/$NAME.app" "$APP"

# 2. Python 本體
echo "==> 複製 Python $PY_VER"
ditto "$PY_ROOT" "$RES/python"
# uv 的 Python 帶 EXTERNALLY-MANAGED 標記；我們直接複製套件，不經 pip，所以不受影響
# libpython 自己的 install name 還記著 uv 的絕對路徑；改成和直譯器載入它的方式一致
install_name_tool -id "@executable_path/../lib/libpython$PY_VER.dylib" \
  "$RES/python/lib/libpython$PY_VER.dylib" 2>/dev/null

# 3. 相依套件（從已測試過的 .venv 複製，版本與開發環境一致）
echo "==> 複製相依套件"
SITE_DST="$RES/python/lib/python$PY_VER/site-packages"
mkdir -p "$SITE_DST"
rsync -a --exclude '__pycache__' --exclude '_virtualenv.py' --exclude '_virtualenv.pth' \
  "$SITE_SRC/" "$SITE_DST/"

# 4. 程式碼（ui/ 必須和 app/ 同層：server.py 以相對位置找 ui/）
echo "==> 複製程式碼"
mkdir -p "$RES/src"
for d in app engine ui; do
  rsync -a --exclude '__pycache__' "$SRC/$d" "$RES/src/"
done

# 5. 啟動器：只用相對路徑
cat > "$APP/Contents/MacOS/launch" <<'LAUNCH'
#!/bin/bash
# 自給自足版：Python 與程式碼都在 .app 內，不依賴任何外部資料夾。
RES="$(cd "$(dirname "$0")/../Resources" && pwd)"
export DT_ICNS="$RES/AppIcon.icns"
# -s：不讀使用者的 site-packages；-B：不在 /Applications 裡寫 .pyc（已預先編譯）
exec "$RES/python/bin/python3" -s -B "$RES/src/app/gui.py"
LAUNCH
chmod +x "$APP/Contents/MacOS/launch"

# 6. Finder 顯示中文名稱（檔名維持 ASCII）
# Finder 只有在「檔名 = Info.plist 的 CFBundleDisplayName」時才會套用在地化名稱，
# 否則會當成使用者自己改過名而顯示檔名。所以 Info.plist 放英文（與檔名相同），
# 中文只放在 lproj 裡。
PL="$APP/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleDisplayName $NAME" "$PL"
/usr/libexec/PlistBuddy -c "Set :CFBundleName $NAME" "$PL"
/usr/libexec/PlistBuddy -c "Add :CFBundleDevelopmentRegion string en" "$PL"
/usr/libexec/PlistBuddy -c "Add :LSHasLocalizedDisplayName bool true" "$PL"
for lp in zh-Hant zh_TW; do
  mkdir -p "$RES/$lp.lproj"
  printf 'CFBundleName = "%s";\nCFBundleDisplayName = "%s";\n' "$DISPLAY_NAME" "$DISPLAY_NAME" \
    > "$RES/$lp.lproj/InfoPlist.strings"
done

# 7. 預先編譯。unchecked-hash：複製檔案改變了修改時間也不會讓 .pyc 失效
echo "==> 預先編譯"
"$RES/python/bin/python3" -m compileall -q --invalidation-mode unchecked-hash \
  "$RES/src" "$RES/python/lib/python$PY_VER" >/dev/null 2>&1 || true

# 8. 最後才簽署（簽署之後任何修改都會讓簽章失效）
echo "==> 簽署"
codesign --force --deep -s - "$APP"
codesign --verify --deep --strict "$APP"

echo
echo "==> 已建立：${APP}（$(du -sh "$APP" | cut -f1)）"
echo "    安裝：ditto \"$APP\" \"/Applications/$NAME.app\""
