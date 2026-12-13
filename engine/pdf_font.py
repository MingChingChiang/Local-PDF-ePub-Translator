"""讓 PDF 譯文固定用 Iansui（芫荽）字型。

BabelDOC 0.7.1 的排版核心是編譯好的 Rust 模組，只接受它內建清單裡的字型
（以檔案的 SHA3 比對，加別的字型會直接報錯），沒辦法直接指定 Iansui。做法分兩步：

1. 翻譯時把 primary_font_family 設成 "script"：譯文（含粗體標題、英數字）
   全部用同一套字型 LXGW WenKai TC 排版，而且每個字都有自己的座標。
2. PDF 寫好之後，把檔案裡內嵌的 LXGW WenKai TC 的字形，逐字換成 Iansui 同一個字的字形。
   字的位置、文字內容（複製貼上、搜尋）都不變，只有長相換掉。
   Iansui 沒有的字（少數罕用字）保留原本的字形，不會變成空白或方框。

兩套字型都源自 Klee One，英數字寬度完全相同、中文字寬都是全形，換了也不會擠或歪。
只在 PDF 工作行程裡用（pdf_worker.py），不影響 ePub。
"""
from __future__ import annotations

import io
import os
import pwd
import re
from pathlib import Path

FONT_FILE = "Iansui-Regular.ttf"
FONT_NAME = "Iansui-Regular"
BUNDLED = Path(__file__).resolve().parent / "fonts" / FONT_FILE
# BabelDOC 在 script 模式下替繁體中文排版用的字型（字型清單裡的檔名）
SOURCE_FONT_FILE = "LXGWWenKaiTC-Regular.1.520.ttf"
_SOURCE_PDF_NAME = re.compile(r"LXGW(?:#20| )?WenKai(?:#20| )?TC")


def find_font() -> Path | None:
    """先用 app 內附的那份；萬一被刪了，再找使用者自己安裝的。

    工作行程的 HOME 被改成 app 的引擎資料夾，所以用 pwd 取真正的家目錄。
    """
    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    for p in (BUNDLED, real_home / "Library" / "Fonts" / FONT_FILE,
              Path("/Library/Fonts") / FONT_FILE):
        if p.is_file():
            return p
    return None


def _ref(value: str) -> int | None:
    m = re.match(r"\s*\[?\s*(\d+)\s+0\s+R", value or "")
    return int(m.group(1)) if m else None


def _source_fonts(doc) -> list[tuple[list[int], int]]:
    """找出 PDF 裡內嵌的 LXGW WenKai TC：回傳 [(要改名的物件 xref, 字型檔 xref)]。"""
    found: dict[int, list[int]] = {}
    for xref in range(1, doc.xref_length()):
        try:
            if doc.xref_get_key(xref, "Subtype")[1] != "/Type0":
                continue
            base = doc.xref_get_key(xref, "BaseFont")[1]
        except Exception:                                    # noqa: BLE001
            continue
        if not _SOURCE_PDF_NAME.search(base):
            continue
        if doc.xref_get_key(xref, "Encoding")[1] != "/Identity-H":
            continue
        cid = _ref(doc.xref_get_key(xref, "DescendantFonts")[1])
        if cid is None:
            continue
        # 字碼 = 字形編號（CIDToGIDMap 不存在或為 Identity）才能逐字對應
        c2g = doc.xref_get_key(cid, "CIDToGIDMap")
        if c2g[0] not in ("null",) and c2g[1] != "/Identity":
            continue
        desc = _ref(doc.xref_get_key(cid, "FontDescriptor")[1])
        ff = _ref(doc.xref_get_key(desc, "FontFile2")[1]) if desc else None
        if ff is None:
            continue
        found.setdefault(ff, []).extend([xref, cid, desc])
    return [(sorted(set(v)), k) for k, v in found.items()]


def _rename(doc, xrefs: list[int]) -> None:
    for x in xrefs:
        for key in ("BaseFont", "FontName"):
            kind, val = doc.xref_get_key(x, key)
            if kind != "name":
                continue
            prefix = val[1:].split("+", 1)[0] + "+" if "+" in val else ""
            doc.xref_set_key(x, key, f"/{prefix}{FONT_NAME}")


class GlyphSwapper:
    """把 LXGW 字形換成 Iansui 字形。兩個字型各只讀一次，dual 與 mono 共用。"""

    def __init__(self, iansui: Path, source_font: Path):
        from fontTools.ttLib import TTFont
        self.ia = TTFont(str(iansui), lazy=True)
        self.ia_cmap = self.ia.getBestCmap()
        self.ia_glyphs = self.ia.getGlyphSet()
        src = TTFont(str(source_font), lazy=True)
        # 字形編號 → Unicode（內嵌的子集字型通常沒有 cmap，所以查完整原檔）
        self.gid2uni: dict[int, int] = {}
        for uni, name in sorted(src.getBestCmap().items()):
            self.gid2uni.setdefault(src.getGlyphID(name), uni)
        self.src_glyph_count = len(src.getGlyphOrder())
        self._cache: dict[str, object] = {}

    def _iansui_glyph(self, name: str):
        if name not in self._cache:
            from fontTools.pens.recordingPen import DecomposingRecordingPen
            from fontTools.pens.ttGlyphPen import TTGlyphPen
            rec = DecomposingRecordingPen(self.ia_glyphs)
            self.ia_glyphs[name].draw(rec)
            pen = TTGlyphPen(None)
            rec.replay(pen)
            self._cache[name] = pen.glyph()
        return self._cache[name]

    def swap_font_bytes(self, data: bytes) -> tuple[bytes, int, int]:
        """回傳（新字型檔, 換掉幾個字, 保留原樣幾個字）。"""
        import copy
        from fontTools.ttLib import TTFont
        emb = TTFont(io.BytesIO(data))
        order = emb.getGlyphOrder()
        if len(order) != self.src_glyph_count:
            # 子集化時重新編號了，字形編號對不上原檔：不冒險，整個不換
            raise ValueError(f"內嵌字型有 {len(order)} 個字形，原檔 {self.src_glyph_count} 個，對不上")
        glyf, hmtx = emb["glyf"], emb["hmtx"]
        swapped = kept = 0
        for gid, name in enumerate(order):
            uni = self.gid2uni.get(gid)
            if uni is None or glyf[name].numberOfContours == 0:
                continue                        # 沒用到的字形（子集化後是空的）或空白字元
            ia_name = self.ia_cmap.get(uni)
            if ia_name is None:
                kept += 1                       # Iansui 沒有這個字：保留原字形
                continue
            g = copy.deepcopy(self._iansui_glyph(ia_name))
            glyf[name] = g
            g.recalcBounds(glyf)
            adv = hmtx[name][0]                 # 字寬沿用原本的：位置是照它排的
            hmtx[name] = (adv, getattr(g, "xMin", 0))
            swapped += 1
        for t in ("hdmx", "LTSH", "VDMX"):      # 和舊字形綁在一起的快取表
            if t in emb:
                del emb[t]
        out = io.BytesIO()
        emb.save(out)
        return out.getvalue(), swapped, kept

    def apply(self, pdf_path: Path) -> dict:
        """就地改寫一個 PDF。找不到 LXGW 就什麼都不做。"""
        import pymupdf
        doc = pymupdf.open(str(pdf_path))
        stats = {"fonts": 0, "swapped": 0, "kept": 0}
        try:
            for rename_xrefs, ff in _source_fonts(doc):
                new, swapped, kept = self.swap_font_bytes(doc.xref_stream(ff))
                if not swapped:
                    continue
                doc.update_stream(ff, new)
                doc.xref_set_key(ff, "Length1", str(len(new)))
                _rename(doc, rename_xrefs)
                stats["fonts"] += 1
                stats["swapped"] += swapped
                stats["kept"] += kept
            if stats["fonts"]:
                tmp = pdf_path.with_name(pdf_path.name + ".iansui.tmp")
                doc.save(str(tmp), garbage=1, deflate=True)
                doc.close()
                os.replace(tmp, pdf_path)
        finally:
            if not doc.is_closed:
                doc.close()
        return stats
