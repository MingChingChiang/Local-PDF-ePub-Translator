# 第三方元件（Third-party notices）

`package-app.sh` 產生的 app 會隨附下列元件。各元件的完整授權條款
也一併複製在 app 內（`Contents/Resources/python/lib/python3.12/site-packages/*.dist-info/`）。

## 直接使用的元件

| 元件 | 用途 | 授權 |
|---|---|---|
| [BabelDOC](https://github.com/funstory-ai/BabelDOC) 0.7.1 | PDF 版面分析與排版 | AGPL-3.0 |
| [PyMuPDF](https://github.com/pymupdf/PyMuPDF) | PDF 讀寫 | AGPL-3.0（或 Artifex 商業授權） |
| [fontTools](https://github.com/fonttools/fonttools) | PDF 譯文字形替換 | MIT |
| [lxml](https://lxml.de/) | ePub（XHTML）解析 | BSD-3-Clause |
| [Requests](https://requests.readthedocs.io/) | 翻譯服務連線 | Apache-2.0 |
| [Pillow](https://python-pillow.org/) | 圖示轉換 | MIT-CMU |
| [PyObjC](https://github.com/ronaldoussoren/pyobjc) | macOS 原生視窗（AppKit、WebKit） | MIT |
| [Python](https://www.python.org/)（[python-build-standalone](https://github.com/astral-sh/python-build-standalone)） | 執行環境 | PSF License |

BabelDOC 另外會帶入 ONNX Runtime（MIT）、OpenCV（Apache-2.0）、NumPy、SciPy、
scikit-learn（BSD）、httpx（BSD-3-Clause）、tiktoken（MIT）、OpenAI Python SDK（Apache-2.0）等相依套件。

## 字型

| 字型 | 用途 | 授權 |
|---|---|---|
| [Iansui（芫荽）](https://github.com/ButTaiwan/iansui) 1.012 | PDF 譯文字型，隨附於 `engine/fonts/` | SIL Open Font License 1.1（`engine/fonts/OFL.txt`） |

第一次翻譯 PDF 時，BabelDOC 會另外下載它的排版模型與字型（思源黑體／宋體、霞鶩文楷、
Go Noto 等，多為 SIL OFL 1.1）。這些檔案不包含在本專案或 app 裡。

## 翻譯服務

本 app 不包含任何翻譯服務。Google 翻譯免費端點與各家 API 的使用條款，由使用者自行遵守。
