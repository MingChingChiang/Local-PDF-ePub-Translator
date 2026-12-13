"""產生測試用 ePub：含巢狀結構、code/pre、表格、多檔 spine。"""
import sys, zipfile, pathlib

def build(dst, drm=False):
    dst = pathlib.Path(dst); dst.parent.mkdir(parents=True, exist_ok=True)
    ch1 = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Ch1</title></head><body>
<h1>The First Chapter</h1>
<p>This is the opening paragraph of the book.</p>
<p>Here is a second paragraph with <em>emphasis</em> inside it.</p>
<pre><code>def hello():
    return "should NOT be translated"</code></pre>
<ul><li>First list item</li><li>Second list item</li></ul>
<blockquote>A quoted sentence worth keeping.</blockquote>
</body></html>"""
    ch2 = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Ch2</title></head><body>
<h2>Second Chapter</h2>
<p>Another paragraph in the second file.</p>
<table><tr><th>Header cell</th><td>Data cell</td></tr></table>
<p>   </p>
</body></html>"""
    opf = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">
 <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
  <dc:identifier id="id">test-001</dc:identifier><dc:title>Test Book</dc:title>
  <dc:language>en</dc:language></metadata>
 <manifest>
  <item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/>
  <item id="c2" href="ch2.xhtml" media-type="application/xhtml+xml"/>
 </manifest>
 <spine><itemref idref="c1"/><itemref idref="c2"/></spine>
</package>"""
    container = """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
 <rootfiles><rootfile full-path="OEBPS/content.opf"
   media-type="application/oebps-package+xml"/></rootfiles></container>"""
    if dst.exists(): dst.unlink()
    with zipfile.ZipFile(dst, "w") as z:
        z.writestr("mimetype", "application/epub+zip", zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", container)
        z.writestr("OEBPS/content.opf", opf)
        z.writestr("OEBPS/ch1.xhtml", ch1)
        z.writestr("OEBPS/ch2.xhtml", ch2)
        if drm:
            z.writestr("META-INF/encryption.xml", "<encryption/>")
    return dst

if __name__ == "__main__":
    print(build(sys.argv[1], drm=(len(sys.argv) > 2 and sys.argv[2] == "drm")))
