# 文件翻譯器（Document Translator）

把排版好的文件翻譯成雙語對照版本。macOS app，雙擊啟動。

| 格式 | 狀態 | 翻譯服務 |
|---|---|---|
| **ePub** | ✅ 可用 | Google 免費端點／任何 OpenAI 相容 API |
| **PDF** | ✅ 可用 | 同上。保留原始排版，輸出左右對照與純譯文兩份 |

## 安裝到「應用程式」資料夾

```bash
./package-app.sh
ditto "dist/release/Document Translator.app" "/Applications/Document Translator.app"
```

`package-app.sh` 會把 Python、相依套件與程式碼全部複製進 .app（約 780 MB，其中 PDF 引擎約 650 MB），
裝好之後不再依賴專案資料夾或 `.venv`。Finder 顯示名稱為「文件翻譯器」。

- 裝進去的是**當下的快照**：程式碼更新後要重新執行 `package-app.sh` 並再拷貝一次。
- 設定與 API 金鑰在 app 專屬資料夾 `~/Library/Application Support/Document Translator/config.toml`
  （權限 0600，可直接編輯；設定頁有「在 Finder 中顯示」）。舊版的
  `~/.config/document-translator/config.toml` 會在第一次開啟新版時自動搬過去。
- 翻譯快取在 `~/Library/Caches/Document Translator/books/`，一本書一個檔：
  整本完整翻完就刪掉；有失敗段落、被限流或取消則保留，重選同一本書會從中斷處繼續。
  每 30 天清一次：刪掉 30 天沒動過的書（進行中的不刪）。清理由 app 自己在開啟時
  與開著期間檢查，不另外安裝系統排程——快取只會在 app 執行時增加。
- 被限流時的等待階梯（預設 1、2、5、10 分鐘）可在設定頁調整；服務若在回應中
  附上 Retry-After，就照服務的（最多 60 分鐘）。
- 輸出檔在 `~/Documents/Document Translator/`。重新安裝以上都不會遺失。
- `build-app.sh` 是開發用：產生的 .app 只是外殼，執行的是專案資料夾裡的程式碼。

## 介面

這是一個真正的 macOS 視窗（AppKit + WKWebView），有自己的 Dock 圖示
與選單列，⌘Q 會一併結束背景伺服器。介面內容由系統內建的 WebKit
繪製——許多 Mac app 都是這樣做的——因此沿用 `ui/` 下的 HTML。

WKWebView 不像瀏覽器那樣免費提供下列功能，`app/gui.py` 逐一補上：
選單列（少了「編輯」選單就無法用 ⌘V 貼上 API 金鑰）、
`<input type="file">` 的 NSOpenPanel、外部連結改用預設瀏覽器開啟。

## 圖示

`APP_ICON.jpeg`（2048×2048）會在 `./build-app.sh` 時自動轉成 `.icns`。
轉換時會依「飽和度」裁掉外圈留白——macOS 自己會套圓角遮罩，
留白會讓圖示在 Dock 裡小一圈並出現雙重圓角。
換圖只要替換這個檔案再重新建置即可。

## 安裝

```bash
./setup.sh      # 建立隔離的 Python 環境（需要 uv）
./build-app.sh  # 產生 dist/Document Translator.app
```

要放進應用程式資料夾：

```bash
cp -R "dist/Document Translator.app" /Applications/
```

## 使用

雙擊 app → 瀏覽器開啟介面 → 把 ePub 拖進去。
輸出在 `~/Documents/Document Translator/`，檔名加上 `.bilingual`。

## 翻譯服務

**Google 翻譯（預設）**：不需金鑰、不花錢。用的是
`translate_a/single?client=gtx`，與 Local_Translator 擴充功能相同。

**自訂 API**：任何 OpenAI 相容端點（Gemini、Grok、OpenAI、DeepSeek…）。
設定頁可挑預設或自行輸入 Base URL。

API key **依 Base URL 分開儲存**，切換端點會自動帶出對應的金鑰。

## 設定檔

`~/.config/document-translator/config.toml`，權限 `0600`。
金鑰只存在這裡，不會出現在命令列參數（不會被 `ps` 看到），
也不會回傳給前端介面。

## 設計重點

- **譯文插在原文下方**，保留原始內容，不是取代
- **`code`／`pre`／`script` 不翻譯**
- **巢狀元素不重複翻譯**（`<p>` 裡的 `<em>` 只算一次）
- **單一批次失敗不會毀掉整本書**，標記後繼續
- **DRM 保護的 ePub** 會明確拒絕並說明原因
- 重新打包時 `mimetype` 置首且不壓縮（ePub 規格要求）

## 限制

- 商店購買的 DRM ePub 無法處理
- 純圖片書（無文字層）無法翻譯
- Google 免費端點是非官方的，可能隨時失效或擋量；
  長文件建議設定 RPM 或改用 API

## 測試

```bash
.venv/bin/python tests/test_translators.py   # 翻譯後端
.venv/bin/python tests/test_epub.py          # ePub 引擎
.venv/bin/python tests/test_epub_edge.py     # 行內 code、表格、錯誤處理
.venv/bin/python tests/test_resilience.py    # 限流冷卻、取消、快取
.venv/bin/python tests/test_server.py        # 本機伺服器
.venv/bin/python tests/test_webview.py       # 用真正的 WKWebView 跑頁面
.venv/bin/python tests/test_storage.py       # 設定位置、快取刪除與月清理、等待階梯
.venv/bin/python tests/test_pdf.py           # PDF（真的跑 BabelDOC，需約 325 MB 模型，存在 .pdf-engine-test/）
```

## PDF

- 排版引擎是 [BabelDOC](https://github.com/funstory-ai/BabelDOC) 0.7.1（版本固定：
  官方說明它的 Python API 屬內部介面，升級前要重跑 `tests/test_pdf.py`）。
  沒有用 pdf2zh-next，直接呼叫 BabelDOC，少了網頁介面等用不到的相依套件。
- 翻譯請求一律經過本 app 自己的後端：手動選的服務、等待階梯、Retry-After、
  一本書一個快取（翻完即刪、每月清理）都和 ePub 相同。BabelDOC 自己的快取不使用。
- 每個 PDF 工作在獨立行程執行（BabelDOC 會再開子行程、載入 onnxruntime）。
  取消＝結束整個行程群組；app 結束時工作行程也會跟著結束。
- 一次只送一個請求，對免費 Google 端點最溫和。
- 第一次翻 PDF 會下載排版模型與字型，約 325 MB，存在
  `~/Library/Application Support/Document Translator/pdf-engine/`，之後不再下載。
- 掃描版 PDF（沒有文字層）無法翻譯，會直接說明。
- 輸出：`書名.bilingual.pdf`（左右對照）與 `書名.translated.pdf`（純譯文）。
- 繁體中文譯文固定用 **Iansui（芫荽）** 字型，粗體標題、英數字也一樣（Iansui 只有一種粗細）。
  BabelDOC 的排版核心只接受它內建的字型，所以做法是：先用它內建的 LXGW 文楷 TC 排版
  （script 模式，譯文全部同一套字型），寫好 PDF 後再把內嵌字型的字形逐字換成 Iansui
  （`engine/pdf_font.py`）。兩者都源自 Klee One，字寬相同，位置不會跑掉；
  Iansui 沒有的罕用字保留文楷字形。字型檔隨 app 附在 `engine/fonts/`。簡體中文不套用。

## 授權備註

BabelDOC 為 **AGPL-3.0**。自用無妨；若要對外散布此 app，需遵守同樣的授權條款。
Iansui 字型為 SIL Open Font License 1.1（`engine/fonts/OFL.txt`）。
