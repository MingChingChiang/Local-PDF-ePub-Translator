"""HTML 翻譯引擎測試：雙語對照、僅譯文、保留樣式與腳本、限流重試、取消與快取。"""
import os as _os
import pathlib
import sys
import tempfile as _tf

_os.environ.setdefault("DT_CONFIG_DIR", _tf.mkdtemp(prefix="dt-cfg-test-"))
_os.environ.setdefault("DT_CACHE_DIR", _tf.mkdtemp(prefix="dt-cache-test-"))

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lxml import etree

from engine.cache import CachedBackend, TranslationCache, book_id_for
from engine.html import HtmlError, HtmlTranslator
from engine.translators import FatalTranslationError, RateLimitError, Usage

fails = []


def check(label, got, want):
    ok = got == want
    print(("  PASS " if ok else "  FAIL ") + label)
    if not ok:
        print(f"      期望: {want!r}\n      實得: {got!r}")
        fails.append(label)


class FakeBackend:
    def __init__(self, fail_times=0, err_cls=None):
        self.usage = Usage()
        self.seen = []
        self.fail_times = fail_times
        self.err_cls = err_cls
        self.rpm = 60

    def translate_batch(self, texts):
        self.seen.append(list(texts))
        if self.fail_times > 0:
            self.fail_times -= 1
            raise self.err_cls("模擬錯誤")
        self.usage.requests += 1
        return [f"【譯】{t}" for t in texts]


SAMPLE_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <title>Demo Page</title>
  <style>.hero { font-weight: bold; }</style>
</head>
<body>
  <article>
    <h1>Hello World</h1>
    <p>Call <code>run()</code> to start the app.</p>
    <pre><code># do not translate
print("hi")</code></pre>
    <ul>
      <li>First item</li>
      <li><p>Nested paragraph</p></li>
    </ul>
    <table>
      <tr><th>Name</th><th>Notes</th></tr>
      <tr><td>Alpha</td><td>Fast</td></tr>
    </table>
    <details><summary>More info</summary><p>Hidden detail.</p></details>
    <div class="note">Leaf div text.</div>
    <p><img src="pic.png" alt="pic">Caption text</p>
  </article>
  <script>const msg = "do not translate";</script>
</body>
</html>
"""

print("1. 雙語對照模式（bilingual）")
bk = FakeBackend()
tr = HtmlTranslator(bk, batch_size=5, output_mode="bilingual")
out = tr.translate_html(SAMPLE_HTML)
doc = etree.fromstring(out.encode("utf-8"), parser=etree.HTMLParser(recover=True))

check("保留 DOCTYPE 與內嵌雙語樣式",
      out.startswith("<!DOCTYPE html>") and "data-dt-bilingual" in out and ".dt-translated" in out, True)
check("自動補上 UTF-8 charset meta", 'charset="UTF-8"' in out, True)
check("標題不重複 h1（譯文用 p）", len(doc.xpath("//h1")), 1)
check("標題譯文存在", "【譯】Hello World" in out, True)
check("行內 code 不被翻譯且後半句保留",
      all("run()" not in s for batch in bk.seen for s in batch)
      and "【譯】Call to start the app." in out, True)
check("pre/code 與 script 不被翻譯",
      all("do not translate" not in s for batch in bk.seen for s in batch)
      and '<script>const msg = "do not translate";</script>' in out, True)
check("清單項數不增加（譯文插在 li 內部）", len(doc.xpath("//li")), 2)
check("表格欄數不增加（譯文插在 th/td 內部）", len(doc.xpath("//th")) == 2 and len(doc.xpath("//td")) == 2, True)
check("details/summary 與葉節點 div 都有翻譯",
      "【譯】More info" in out and "【譯】Leaf div text." in out, True)
check("統計區塊數大於 0 且無失敗", tr.stats.blocks > 0 and tr.stats.failed_blocks == 0, True)

print("\n2. 僅譯文模式（translated）")
out_only = HtmlTranslator(FakeBackend(), output_mode="translated").translate_html(SAMPLE_HTML)
doc_only = etree.fromstring(out_only.encode("utf-8"), parser=etree.HTMLParser(recover=True))
check("僅譯文不注入雙語樣式", "data-dt-bilingual" not in out_only, True)
check("僅譯文標題只留譯文", doc_only.xpath("//h1/text()"), ["【譯】Hello World"])
check("僅譯文段落保留 img 且取代文字",
      len(doc_only.xpath("//img[@src='pic.png']")) == 1 and "【譯】Caption text" in out_only
      and "Caption text" not in out_only.replace("【譯】Caption text", ""), True)
check("僅譯文不翻譯 script/pre",
      '<script>const msg = "do not translate";</script>' in out_only and 'print("hi")' in out_only, True)

print("\n3. 檔案讀寫與錯誤處理")
tmp = pathlib.Path(_tf.mkdtemp(prefix="dt-html-test-"))
src_f = tmp / "page.html"
dst_f = tmp / "page.bilingual.html"
src_f.write_text(SAMPLE_HTML, encoding="utf-8")
stats = HtmlTranslator(FakeBackend()).translate(src_f, dst_f)
check("輸出檔存在且有翻譯區塊", dst_f.exists() and stats.blocks > 0, True)

try:
    HtmlTranslator(FakeBackend()).translate_html("<html><body><pre>code only</pre></body></html>")
    check("無可翻譯文字應拋出 HtmlError", False, True)
except HtmlError:
    check("無可翻譯文字應拋出 HtmlError", True, True)

print("\n4. 限流等待、降速、取消與快取續跑")
slept = []
bk_rl = FakeBackend(fail_times=1, err_cls=RateLimitError)
out_rl = HtmlTranslator(bk_rl, rate_limit_waits=(10, 20),
                        sleep=lambda s: slept.append(s)).translate_html("<p>Hello</p>")
check("遇到 429 等待冷卻後成功", "【譯】Hello" in out_rl and sum(slept) == 10, True)
check("遇到限流後有降速", bk_rl.rpm < 60, True)

try:
    HtmlTranslator(FakeBackend(), should_stop=lambda: True).translate_html("<p>Hello</p>")
    check("取消會中止", False, True)
except HtmlError as e:
    check("取消訊息正確", "取消" in str(e), True)

try:
    HtmlTranslator(FakeBackend(fail_times=1, err_cls=FatalTranslationError)).translate_html("<p>Hello</p>")
    check("致命錯誤立刻中止", False, True)
except FatalTranslationError:
    check("致命錯誤立刻中止", True, True)

html_file = tmp / "resume.html"
html_file.write_text("<html><body><p>Para one.</p><p>Para two.</p></body></html>", encoding="utf-8")
bid = book_id_for(html_file)
cache = TranslationCache("test", "zh-TW", "m1", book_id=bid)
cb1 = CachedBackend(FakeBackend(), cache)
HtmlTranslator(cb1, batch_size=1).translate(html_file, tmp / "r1.html")
check("第一次翻譯全部未命中快取", cb1.misses == 2 and cb1.hits == 0, True)
bk2 = FakeBackend()
cb2 = CachedBackend(bk2, cache)
HtmlTranslator(cb2, batch_size=1).translate(html_file, tmp / "r2.html")
check("第二次翻譯全部命中快取且不發請求", cb2.hits == 2 and bk2.usage.requests == 0, True)
cache.delete()

print()
print("全部通過 ✅" if not fails else f"有 {len(fails)} 項失敗 ❌")
sys.exit(1 if fails else 0)
