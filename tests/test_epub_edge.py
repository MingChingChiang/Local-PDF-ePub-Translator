"""針對先前漏測的情況：行內 code、表格結構、錯誤處理、XHTML 自閉合標籤。"""
import sys, pathlib, zipfile, re, json
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from lxml import etree
from engine.epub import EpubTranslator, EpubError, _block_text
from engine.translators import FatalTranslationError, RateLimitError

TMP = pathlib.Path("/private/tmp/claude-501/s/983689170709/scratchpad")
fails = []
def check(label, got, want):
    ok = got == want
    print(("  PASS " if ok else "  FAIL ") + label)
    if not ok:
        print(f"      期望: {want!r}\n      實得: {got!r}"); fails.append(label)

def make_tricky(dst):
    """含行內 code、表格、自閉合標籤、epub:type 的測試書。"""
    ch = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
<head><title>T</title></head><body>
<h1>Chapter Title</h1>
<p>Call <code>foo()</code> to start the engine.</p>
<p>See <a id="anchor1"/>the note below for details.</p>
<table><tr><th>Name</th><td>Value</td></tr></table>
<ul><li>Alpha item</li><li>Beta item</li></ul>
<dl><dt>Term one</dt><dd>Definition one</dd></dl>
<p epub:type="footnote">A footnote paragraph here.</p>
</body></html>"""
    opf = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="id">t</dc:identifier>
<dc:title>T</dc:title><dc:language>en</dc:language></metadata>
<manifest><item id="c" href="c.xhtml" media-type="application/xhtml+xml"/></manifest>
<spine><itemref idref="c"/></spine></package>"""
    cont = """<?xml version="1.0"?><container version="1.0"
 xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>
 <rootfile full-path="OEBPS/content.opf"
 media-type="application/oebps-package+xml"/></rootfiles></container>"""
    if dst.exists(): dst.unlink()
    with zipfile.ZipFile(dst, "w") as z:
        z.writestr("mimetype", "application/epub+zip", zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", cont)
        z.writestr("OEBPS/content.opf", opf)
        z.writestr("OEBPS/c.xhtml", ch)
    return dst

class FB:
    def __init__(self): self.seen = []
    def translate_batch(self, t):
        self.seen.extend(t); return [f"【譯】{x}" for x in t]

print("1. 行內 code 後的文字不可遺失")
check("tail 保留", _block_text(etree.fromstring(
    '<p>Call <code>foo()</code> to start the engine.</p>')),
    "Call to start the engine.")
check("多個行內元素", _block_text(etree.fromstring(
    '<p>A <em>b</em> c <code>d</code> e</p>')), "A b c e")

src = make_tricky(TMP / "tricky.epub")
out = TMP / "tricky.out.epub"
bk = FB()
st = EpubTranslator(bk).translate(src, out)
with zipfile.ZipFile(out) as z:
    ch = z.read("OEBPS/c.xhtml").decode()

print("2. 送去翻譯的內容完整")
check("含後半句", any("to start the engine" in t for t in bk.seen), True)
check("自閉合標籤後的字沒掉", any("the note below" in t for t in bk.seen), True)

print("3. 表格結構未被破壞")
row = re.search(r"<tr.*?</tr>", ch, re.S).group(0)
check("仍是 2 格", len(re.findall(r"<t[hd][ >]", row)), 2)
check("譯文在儲存格內", "dt-translated" in row, True)

print("4. 清單結構未被破壞")
ul = re.search(r"<ul.*?</ul>", ch, re.S).group(0)
check("仍是 2 個 li", len(re.findall(r"<li[ >]", ul)), 2)
dl = re.search(r"<dl.*?</dl>", ch, re.S).group(0)
check("dt/dd 各 1 個", (len(re.findall(r"<dt[ >]", dl)), len(re.findall(r"<dd[ >]", dl))), (1, 1))

print("5. 標題不會多出一個 h1")
check("只有 1 個 h1", len(re.findall(r"<h1[ >]", ch)), 1)
check("標題譯文用 p", 'class="dt-translated"' in ch, True)

print("6. 輸出仍是合法 XML")
try:
    root = etree.fromstring(ch.encode())
    check("根元素是 xhtml html", root.tag, "{http://www.w3.org/1999/xhtml}html")
except etree.XMLSyntaxError as e:
    check("XML 合法", f"失敗 {e}", True)

print("7. 金鑰錯誤必須失敗，不可回報完成（最重要）")
class Dead:
    def translate_batch(self, t):
        raise FatalTranslationError("API 金鑰無效或沒有權限（401）")
try:
    EpubTranslator(Dead()).translate(src, TMP / "dead.epub")
    check("應拋出錯誤", "回報成功了", "FatalTranslationError")
except FatalTranslationError as e:
    check("401 立刻中止", "401" in str(e), True)
except EpubError as e:
    check("以 EpubError 中止也可接受", True, True)

print("8. 連續失敗會中止，不會整本跑完才說沒翻到")
class AlwaysFail:
    def __init__(self): self.n = 0
    def translate_batch(self, t):
        self.n += 1; raise RuntimeError("伺服器錯誤")
af = AlwaysFail()
try:
    EpubTranslator(af, batch_size=1).translate(src, TMP / "af.epub")
    check("應中止", "沒中止", "EpubError")
except EpubError:
    check("中止且未無限重試", af.n <= 4, True)

print("9. 429 會退避重試後成功")
class Flaky:
    def __init__(self): self.n = 0
    def translate_batch(self, t):
        self.n += 1
        if self.n == 1: raise RateLimitError("429")
        return [f"【譯】{x}" for x in t]
fl = Flaky()
st2 = EpubTranslator(fl).translate(src, TMP / "fl.epub")
check("重試後成功", st2.blocks > 0, True)
check("確實重試過", fl.n >= 2, True)

print("10. 部分失敗會被記錄")
class Half:
    def __init__(self): self.n = 0
    def translate_batch(self, t):
        self.n += 1
        if self.n % 2 == 0: raise RuntimeError("偶發失敗")
        return [f"【譯】{x}" for x in t]
st3 = EpubTranslator(Half(), batch_size=2).translate(src, TMP / "half.epub")
check("有記錄失敗段落", st3.failed_blocks > 0, True)
check("仍有成功段落", st3.blocks > 0, True)

print()
print("全部通過 ✅" if not fails else f"有 {len(fails)} 項失敗 ❌")
sys.exit(1 if fails else 0)
