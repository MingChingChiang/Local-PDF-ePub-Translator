<p align="center"><img src="docs/icon.png" width="160" alt="文件翻譯器圖示"></p>

# 文件翻譯器（Document Translator）

把 ePub 電子書、PDF 與 HTML 翻譯成雙語對照或僅譯文版本的 macOS app。
翻譯服務由你自己選：免費的 Google 翻譯端點，或任何 OpenAI 相容 API（自備金鑰）。
除了你選的翻譯服務，所有處理都在本機完成。

> **English summary** — A macOS app that translates ePub books, PDFs, and HTML files into bilingual or translated-only
> editions (original + translation), defaulting to Traditional Chinese (Taiwan).
> Choose the free Google Translate endpoint or any OpenAI-compatible API with your own key.
> PDF layout is preserved via [BabelDOC](https://github.com/funstory-ai/BabelDOC).
> Licensed under AGPL-3.0.
>
> **All code, tests and documentation in this repository were written by
> [Claude Code](https://claude.com/claude-code) (Anthropic's Claude).** The repository owner
> described what the app should do, made the decisions, and tested it with their own API key.
> See [How this project was made](#這個專案怎麼做出來的).

| 格式 | 輸出 |
|---|---|
| **ePub** | `書名.bilingual.epub`（譯文插在每段原文下方）或 `書名.translated.epub`（僅譯文） |
| **HTML** | `檔名.bilingual.html`（內嵌雙語樣式，單檔可直接預覽）或 `檔名.translated.html`（僅譯文） |
| **PDF** | `書名.bilingual.pdf`（原文與譯文左右對照，保留原排版）與 `書名.translated.pdf`（純譯文） |

## 功能

- **兩種翻譯服務，手動切換**
  - Google 翻譯免費端點：不需金鑰。這是非官方端點，可能隨時被擋或失效。
  - OpenAI 相容 API：Gemini、Grok、OpenAI、DeepSeek 等，或自訂 Base URL。
    可從端點抓模型清單（「重新整理模型清單」）；金鑰依 Base URL 分開儲存。
- **耐限流**：被限流時依等待階梯（預設 1、2、5、10 分鐘，可調）自動重試；
  服務回應帶 `Retry-After` 時以服務為準（最多 60 分鐘）。
- **可中斷、可接續**：每本書一個翻譯快取。被限流、取消或有失敗段落時保留快取，
  重新選同一個檔案只補翻缺的部分；整本完整翻完就刪除快取，30 天沒動的快取自動清掉。
- **ePub**：`code`／`pre`／`script` 不翻譯；巢狀元素不重複翻譯；單一批次失敗不會毀掉整本書；
  DRM 保護的 ePub 會明確拒絕並說明原因。
- **HTML**：支援 `.html` 與 `.htm`；保留原始排版、樣式與腳本，`code`／`pre`／`script`／`style`／`svg` 不翻譯；
  雙語模式自動內嵌 `<style>`，單檔即可直接用瀏覽器或 Finder 預覽。
- **PDF**：用 BabelDOC 分析版面並重新排版，保留圖片、公式與原始位置。
  繁體中文譯文固定使用 [Iansui（芫荽）](https://github.com/ButTaiwan/iansui) 字型（見下方「PDF」）。
- **原生 macOS 視窗**（AppKit + WKWebView），有 Dock 圖示與選單列，⌘Q 會一併結束背景工作。

## 系統需求

- macOS 12 以上。目前只在 Apple Silicon（arm64）上建置與測試過。
- 從原始碼建置需要 [uv](https://github.com/astral-sh/uv)（`brew install uv`）。
- 磁碟空間：app 本身約 800 MB（其中 PDF 引擎約 650 MB）；
  第一次翻 PDF 會另外下載約 325 MB 的排版模型與字型。

## 從原始碼建置與安裝

```bash
git clone <this repo>
cd Document_Translator
./setup.sh          # 建立 .venv 並安裝相依套件
./package-app.sh    # 產生自給自足的 dist/release/Document Translator.app
ditto "dist/release/Document Translator.app" "/Applications/Document Translator.app"
```

- `package-app.sh` 會把 Python 直譯器、相依套件與程式碼全部複製進 .app，
  裝好之後不再依賴專案資料夾。程式碼更新後要重新打包、再拷貝一次。
- app 以 ad hoc 方式簽署（沒有 Apple 開發者憑證），適合自己建置、自己使用。
- `./build-app.sh` 是開發用：產生的 `dist/Document Translator.app` 只是外殼，
  執行的是專案資料夾裡的程式碼與 `.venv`，改完程式碼不必重新打包。

## 使用

1. 開啟 app，在設定區選翻譯服務。用 API 的話填 Base URL 與 API Key，按「重新整理模型清單」選模型。
2. 把 ePub、PDF 或 HTML 拖進視窗，或點選檔案。
3. 完成後輸出在 `~/Documents/Document Translator/`。同名檔案不會被覆蓋（自動加上 `(1)`）。

## 隱私與資料位置

| 內容 | 位置 |
|---|---|
| 設定與 API 金鑰 | `~/Library/Application Support/Document Translator/config.toml`（權限 0600） |
| 各端點的模型清單（不含金鑰） | 同資料夾的 `model-lists.json` |
| PDF 排版模型與字型 | 同資料夾的 `pdf-engine/` |
| 翻譯快取 | `~/Library/Caches/Document Translator/books/`（一本書一個檔） |
| 輸出 | `~/Documents/Document Translator/` |

- 金鑰只存在上述設定檔：不會出現在命令列參數（`ps` 看不到），也不會回傳給介面。
- 介面由 app 內建的本機伺服器提供，只聽 `127.0.0.1`，每次啟動產生新的隨機存取權杖。
- 文件內容只會送到你選的翻譯服務。

## PDF

- 排版引擎是 [BabelDOC](https://github.com/funstory-ai/BabelDOC) 0.7.1，直接呼叫，不經過 pdf2zh-next。
  版本固定，因為它的 Python API 屬內部介面；升級前要重跑 `tests/test_pdf.py`。
- 翻譯請求一律經過本 app 自己的後端，所以服務選擇、等待階梯、快取都和 ePub 相同。
  一次只送一個請求，對免費端點最溫和。
- 每個 PDF 工作在獨立行程執行；取消時會結束整個行程群組。
- 掃描版 PDF（只有圖片、沒有文字層）無法翻譯，會直接說明。
- **Iansui 字型**：BabelDOC 的排版核心（編譯好的 Rust 模組）只接受它內建的字型，
  無法直接指定其他字型。因此先用內建的霞鶩文楷 TC 排版（script 模式，譯文全部同一套字型），
  寫好 PDF 後再把內嵌字型的字形逐字換成 Iansui（`engine/pdf_font.py`）。
  兩者都源自 Klee One，字寬相同，位置不會跑掉；Iansui 沒有的罕用字保留文楷字形。
  Iansui 只有一種粗細，所以譯文的粗體標題會變成一般粗細。只用在台灣繁體中文。

## 開發

```
app/        gui.py（AppKit 視窗）、server.py（本機 HTTP 伺服器與工作管理）
engine/     translators.py（翻譯後端）、epub.py、html.py、pdf_worker.py、pdf_font.py、cache.py、config.py
ui/         介面（HTML／CSS／JS，由 WKWebView 顯示）
tests/      測試（全部使用本機假 API，不連真實翻譯服務）
```

```bash
.venv/bin/python tests/test_translators.py   # 翻譯後端
.venv/bin/python tests/test_epub.py          # ePub 引擎
.venv/bin/python tests/test_epub_edge.py     # 行內 code、表格、錯誤處理
.venv/bin/python tests/test_html.py          # HTML 引擎（雙語／僅譯文、樣式保留、快取與重試）
.venv/bin/python tests/test_resilience.py    # 限流冷卻、取消、快取
.venv/bin/python tests/test_server.py        # 本機伺服器
.venv/bin/python tests/test_webview.py       # 用真正的 WKWebView 跑介面
.venv/bin/python tests/test_storage.py       # 設定位置、快取刪除與月清理、等待階梯
.venv/bin/python tests/test_pdf.py           # PDF（真的跑 BabelDOC；模型約 325 MB，存在 .pdf-engine-test/）
```

測試不會讀寫你真正的設定、快取或 PDF 引擎資料夾：它們用 `DT_CONFIG_DIR`、`DT_CACHE_DIR`、
`DT_PDF_ENGINE_HOME` 改到暫存目錄。

圖示由作者以 Google Gemini 生成。來源檔是 `image.jpeg`（已去背、圓角），缺檔時改用 `APP_ICON.jpeg`；
`build-app.sh` 會自動轉成 `.icns`，用 `APP_ICON.jpeg` 時還會裁掉外圈留白（macOS 會自己套圓角遮罩）。
`docs/` 裡是 README 用的小圖示與 GitHub 社群預覽圖。

## 限制

- 商店購買的 DRM ePub 無法處理。
- 掃描版 PDF、純圖片書無法翻譯（沒有 OCR）。
- Google 免費端點是非官方的，長文件建議改用 API。

## 這個專案怎麼做出來的

**這個 app 的程式碼、測試與文件，全部由 [Claude Code](https://claude.com/claude-code)
（Anthropic 的 AI 模型 Claude）撰寫。**

專案擁有者沒有寫程式，負責的是：

- 提出需求：要翻譯哪些格式、輸出長什麼樣子、介面要有哪些功能；
- 做決定：例如手動選擇翻譯服務、PDF 譯文固定用 Iansui 字型、不提供簡體中文、以 AGPL-3.0 公開；
- 用自己的 API 金鑰實際翻譯文件，回報結果與問題。

Claude 負責其餘所有工作：架構設計、程式撰寫、除錯、自動化測試、打包成 macOS app，以及這份文件。
git 歷史裡每個 commit 都附有 `Co-Authored-By: Claude` 標記。

App 圖示由專案擁有者以 Google Gemini 生成。

## 授權

本專案以 **GNU Affero General Public License v3.0** 釋出，全文見 [LICENSE](LICENSE)。
原因是 app 直接使用並隨附 BabelDOC 與 PyMuPDF，兩者都是 AGPL-3.0。

隨附的第三方元件與各自的授權見 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
Iansui 字型為 SIL Open Font License 1.1（[engine/fonts/OFL.txt](engine/fonts/OFL.txt)）。
