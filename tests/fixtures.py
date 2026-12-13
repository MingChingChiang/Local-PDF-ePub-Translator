"""共用測試素材：含行內 code、表格、自閉合標籤的 ePub。"""
import zipfile, pathlib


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
