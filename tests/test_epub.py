import sys, pathlib, zipfile, re
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from engine.epub import EpubTranslator, EpubError

import tempfile
TMP = pathlib.Path(tempfile.mkdtemp(prefix="dt-epub-test-"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from make_epub import build
build(TMP / "book.epub"); build(TMP / "drm.epub", drm=True)

class FakeBackend:
    """可預測的假後端：譯文 = 【譯】原文"""
    def __init__(self): self.seen = []
    def translate_batch(self, texts):
        self.seen.extend(texts)
        return [f"【譯】{t}" for t in texts]

fails = []
def check(label, got, want):
    ok = got == want
    print(("  PASS " if ok else "  FAIL ") + label)
    if not ok:
        print(f"      期望: {want!r}\n      實得: {got!r}"); fails.append(label)

print("1. 基本翻譯流程")
bk = FakeBackend()
out = TMP / "book.bilingual.epub"
stats = EpubTranslator(bk).translate(TMP / "book.epub", out)
check("輸出檔存在", out.exists(), True)
check("處理了 2 個檔案", stats.files, 2)
check("有翻譯區塊", stats.blocks > 0, True)

print("2. ePub 結構合法性")
with zipfile.ZipFile(out) as z:
    names = z.namelist()
    info = z.getinfo("mimetype")
    check("mimetype 是第一個", names[0], "mimetype")
    check("mimetype 未壓縮", info.compress_type, zipfile.ZIP_STORED)
    check("mimetype 內容", z.read("mimetype").decode(), "application/epub+zip")
    ch1 = z.read("OEBPS/ch1.xhtml").decode()
    ch2 = z.read("OEBPS/ch2.xhtml").decode()

print("3. 譯文插入正確")
check("h1 有譯文", "【譯】The First Chapter" in ch1, True)
check("p 有譯文", "【譯】This is the opening paragraph of the book." in ch1, True)
check("li 有譯文", "【譯】First list item" in ch1, True)
check("blockquote 有譯文", "【譯】A quoted sentence worth keeping." in ch1, True)
check("表格 th 有譯文", "【譯】Header cell" in ch2, True)

print("4. code/pre 不被翻譯（關鍵）")
check("code 原文保留", 'return "should NOT be translated"' in ch1, True)
check("code 未被加譯文", "【譯】def hello" not in ch1, True)
sent = "\n".join(bk.seen)
check("code 內容沒送去翻譯", "should NOT be translated" in sent, False)

print("5. 空白段落不送翻譯")
check("沒送空白", any(t.strip() == "" for t in bk.seen), False)

print("6. 巢狀不重複翻譯")
# <em> 在 <p> 裡：應該只翻 p 一次，不是 p 和 em 各一次
n = ch1.count("【譯】Here is a second paragraph with emphasis inside it.")
check("巢狀段落只翻一次", n, 1)

print("7. CSS 有被加入")
with zipfile.ZipFile(out) as z:
    check("css 檔存在", "dt-bilingual.css" in z.namelist(), True)
check("ch1 有引用 css", "dt-bilingual.css" in ch1, True)
check("譯文有 class", 'class="dt-translated"' in ch1, True)

print("8. 輸出可被重新解析（XML 合法）")
from lxml import etree
try:
    etree.fromstring(ch1.encode())
    check("ch1 是合法 XML", True, True)
except etree.XMLSyntaxError as e:
    check("ch1 是合法 XML", f"解析失敗 {e}", True)

print("9. DRM 偵測")
try:
    EpubTranslator(FakeBackend()).translate(TMP / "drm.epub", TMP / "x.epub")
    check("應拒絕 DRM", "沒拒絕", "EpubError")
except EpubError as e:
    check("DRM 訊息清楚", "DRM" in str(e), True)

print("10. 後端失敗不會毀掉整本書")
class FlakyBackend:
    def __init__(self): self.n = 0
    def translate_batch(self, texts):
        self.n += 1
        if self.n == 1: raise RuntimeError("模擬 API 失敗")
        return [f"【譯】{t}" for t in texts]
out2 = TMP / "flaky.epub"
try:
    st = EpubTranslator(FlakyBackend(), batch_size=3).translate(TMP / "book.epub", out2)
    check("仍產出檔案", out2.exists(), True)
except Exception as e:
    check("不應整個失敗", f"例外 {e}", "成功")

print()
print("全部通過 ✅" if not fails else f"有 {len(fails)} 項失敗 ❌")
sys.exit(1 if fails else 0)
