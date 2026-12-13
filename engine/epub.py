"""ePub 雙語翻譯：在每個區塊元素底下插入譯文。

ePub 是 reflowable XHTML，沒有 PDF 的排版問題，所以不需要
版面分析——走 spine、翻譯區塊元素、把譯文插在原文下方即可。
"""
from __future__ import annotations

import logging
import posixpath
import re
import shutil
import zipfile
from dataclasses import dataclass
from pathlib import Path

from lxml import etree

log = logging.getLogger(__name__)

# 會被翻譯的區塊元素
BLOCK_TAGS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "dd", "dt",
              "blockquote", "figcaption", "td", "th", "caption"}
# 這些底下的文字一律不動
SKIP_TAGS = {"script", "style", "pre", "code", "kbd", "samp", "svg", "math"}
XHTML_EXT = {".xhtml", ".html", ".htm"}

BILINGUAL_CSS = """
/* 由 Document Translator 加入 */
.dt-translated {
  color: #1a5490;
  margin-top: .25em;
  margin-bottom: .75em;
}
.dt-translated[data-dt-failed="1"] { color: #a33; }
"""


class EpubError(RuntimeError):
    pass


@dataclass
class EpubStats:
    files: int = 0
    blocks: int = 0
    chars: int = 0


def _localname(tag) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1].lower()


def _has_skipped_ancestor(el) -> bool:
    p = el.getparent()
    while p is not None:
        if _localname(p.tag) in SKIP_TAGS:
            return True
        p = p.getparent()
    return False


def _block_text(el) -> str:
    """取區塊的可見文字；跳過 script/code 等。"""
    parts = []
    for node in el.iter():
        if not isinstance(node.tag, str):
            continue           # 註解／PI
        if _localname(node.tag) in SKIP_TAGS:
            continue
        if node.text:
            parts.append(node.text)
        # tail 屬於父層，但若該節點被跳過，tail 仍要算進來
        if node is not el and node.tail:
            parts.append(node.tail)
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def collect_blocks(root) -> list:
    """找出要翻譯的區塊，排除巢狀（例如 li 裡的 p 只取外層一次）。"""
    out = []
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        if _localname(el.tag) not in BLOCK_TAGS:
            continue
        if _has_skipped_ancestor(el):
            continue
        # 若祖先已被選入，略過，避免重複翻譯同一段文字
        if any(a in out for a in el.iterancestors()):
            continue
        if _block_text(el):
            out.append(el)
    return out


class EpubTranslator:
    def __init__(self, backend, batch_size: int = 20,
                 progress=None, should_stop=None):
        self.backend = backend
        self.batch_size = batch_size
        self.progress = progress or (lambda **kw: None)
        self.should_stop = should_stop or (lambda: False)
        self.stats = EpubStats()

    # ---------- 主流程 ----------
    def translate(self, src: Path, dst: Path) -> EpubStats:
        src, dst = Path(src), Path(dst)
        if not src.is_file():
            raise EpubError(f"找不到檔案：{src}")
        self._check_not_drm(src)

        work = dst.parent / (dst.stem + "._work")
        if work.exists():
            shutil.rmtree(work)
        work.mkdir(parents=True, exist_ok=True)
        try:
            with zipfile.ZipFile(src) as z:
                z.extractall(work)
            targets = self._spine_files(work)
            if not targets:
                raise EpubError("這個 ePub 沒有可翻譯的內文（可能是純圖片書）")

            self.progress(stage="count", current=0, total=len(targets))
            for i, f in enumerate(targets, 1):
                if self.should_stop():
                    raise EpubError("已取消")
                self._translate_file(f)
                self.progress(stage="file", current=i, total=len(targets),
                              name=f.name)
            self._inject_css(work, targets)
            self._repack(work, dst)
            return self.stats
        finally:
            shutil.rmtree(work, ignore_errors=True)

    # ---------- 內部 ----------
    @staticmethod
    def _check_not_drm(src: Path):
        with zipfile.ZipFile(src) as z:
            names = set(z.namelist())
        # Adobe ADEPT / Apple FairPlay 的典型痕跡
        if "META-INF/encryption.xml" in names or "META-INF/rights.xml" in names:
            raise EpubError(
                "這個 ePub 有 DRM 保護（商店購買的書），無法翻譯。"
            )

    def _spine_files(self, work: Path) -> list[Path]:
        """依 OPF 的 spine 順序取出內文檔；取不到就退回掃描所有 XHTML。"""
        opf = self._find_opf(work)
        if opf is None:
            return sorted(p for p in work.rglob("*")
                          if p.suffix.lower() in XHTML_EXT)
        try:
            tree = etree.parse(str(opf))
            ns = {"opf": "http://www.idpf.org/2007/opf"}
            manifest = {}
            for item in tree.findall(".//opf:manifest/opf:item", ns):
                iid = item.get("id")
                href = item.get("href")
                if iid and href:
                    manifest[iid] = href
            out = []
            for ref in tree.findall(".//opf:spine/opf:itemref", ns):
                href = manifest.get(ref.get("idref"))
                if not href:
                    continue
                p = (opf.parent / href).resolve()
                if p.exists() and p.suffix.lower() in XHTML_EXT:
                    out.append(p)
            if out:
                return out
        except etree.XMLSyntaxError as e:
            log.warning("OPF 解析失敗，改為掃描全部 XHTML：%s", e)
        return sorted(p for p in work.rglob("*") if p.suffix.lower() in XHTML_EXT)

    @staticmethod
    def _find_opf(work: Path) -> Path | None:
        container = work / "META-INF" / "container.xml"
        if container.exists():
            try:
                t = etree.parse(str(container))
                ns = {"c": "urn:oasis:names:tc:opendocument:xmlns:container"}
                rf = t.find(".//c:rootfile", ns)
                if rf is not None and rf.get("full-path"):
                    p = work / rf.get("full-path")
                    if p.exists():
                        return p
            except etree.XMLSyntaxError:
                pass
        found = list(work.rglob("*.opf"))
        return found[0] if found else None

    def _translate_file(self, path: Path):
        parser = etree.HTMLParser(recover=True)
        try:
            tree = etree.parse(str(path), parser)
        except OSError as e:
            log.warning("讀取失敗，略過 %s：%s", path.name, e)
            return
        root = tree.getroot()
        if root is None:
            return
        blocks = collect_blocks(root)
        if not blocks:
            return

        texts = [_block_text(b) for b in blocks]
        translated: list[str] = []
        for i in range(0, len(texts), self.batch_size):
            if self.should_stop():
                raise EpubError("已取消")
            chunk = texts[i:i + self.batch_size]
            try:
                translated.extend(self.backend.translate_batch(chunk))
            except Exception as e:
                # 單一批次失敗不該讓整本書作廢：標記後繼續
                log.warning("批次翻譯失敗（%s）：%s", path.name, e)
                translated.extend([""] * len(chunk))
            self.progress(stage="block",
                          current=min(i + self.batch_size, len(texts)),
                          total=len(texts), name=path.name)

        nsmap_xhtml = "{http://www.w3.org/1999/xhtml}"
        for el, orig, tr in zip(blocks, texts, translated):
            if not tr or tr.strip() == orig.strip():
                continue
            tag = _localname(el.tag)
            # 用與原元素相同的命名空間，否則 XHTML 嚴格剖析會掉元素
            new_tag = (nsmap_xhtml + tag) if el.tag.startswith("{http") else tag
            node = etree.Element(new_tag)
            node.set("class", "dt-translated")
            node.text = tr
            el.addnext(node)
            self.stats.blocks += 1
            self.stats.chars += len(orig)

        tree.write(str(path), encoding="utf-8",
                   xml_declaration=True, method="xml")
        self.stats.files += 1

    def _inject_css(self, work: Path, targets: list[Path]):
        css_path = work / "dt-bilingual.css"
        css_path.write_text(BILINGUAL_CSS, encoding="utf-8")
        parser = etree.HTMLParser(recover=True)
        for p in targets:
            try:
                tree = etree.parse(str(p), parser)
            except OSError:
                continue
            root = tree.getroot()
            if root is None:
                continue
            head = None
            for el in root.iter():
                if isinstance(el.tag, str) and _localname(el.tag) == "head":
                    head = el
                    break
            if head is None:
                continue
            rel = posixpath.relpath(css_path.as_posix(), p.parent.as_posix())
            tag = "{http://www.w3.org/1999/xhtml}link" \
                if head.tag.startswith("{http") else "link"
            link = etree.Element(tag)
            link.set("rel", "stylesheet")
            link.set("type", "text/css")
            link.set("href", rel)
            head.append(link)
            tree.write(str(p), encoding="utf-8",
                       xml_declaration=True, method="xml")

    @staticmethod
    def _repack(work: Path, dst: Path):
        """重新打包。mimetype 必須是第一個檔案且不壓縮，否則不是合法 ePub。"""
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            dst.unlink()
        mimetype = work / "mimetype"
        with zipfile.ZipFile(dst, "w") as z:
            if mimetype.exists():
                z.write(mimetype, "mimetype", compress_type=zipfile.ZIP_STORED)
            for p in sorted(work.rglob("*")):
                if not p.is_file() or p == mimetype:
                    continue
                z.write(p, p.relative_to(work).as_posix(),
                        compress_type=zipfile.ZIP_DEFLATED)
