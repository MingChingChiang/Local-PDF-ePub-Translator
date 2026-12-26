"""ePub 雙語翻譯：在每個區塊元素底下插入譯文。

ePub 是 reflowable XHTML，沒有 PDF 的排版問題，所以不需要
版面分析——走 spine、翻譯區塊元素、把譯文插在原文下方即可。
"""
from __future__ import annotations

import logging
import posixpath
import re
import shutil
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path

from lxml import etree

from engine.translators import (FatalTranslationError, RateLimitError,
                                TransientError)

log = logging.getLogger(__name__)

# 會被翻譯的區塊元素
BLOCK_TAGS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "dd", "dt",
              "blockquote", "figcaption", "td", "th", "caption"}
# 這些標籤若在旁邊插入同類兄弟節點會破壞結構
# （td/th 多一欄、li 多一項、dt/dd 定義清單錯亂），改為插在元素「內部」
INSIDE_TAGS = {"td", "th", "li", "dt", "dd", "caption", "figcaption"}
# 標題插在旁邊會多出一個目錄項目，改用 p
HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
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


def _parse_doc(path: Path):
    """優先用 XML 解析。

    ePub 內文必須是合法 XML；用 HTML parser 讀會把 <a id="x"/> 這種
    自閉合標籤當成未閉合，吞掉後面的內容。XML 失敗才退回 HTML 容錯模式。
    """
    xml_parser = etree.XMLParser(resolve_entities=False, recover=False)
    try:
        return etree.parse(str(path), xml_parser), True
    except etree.XMLSyntaxError:
        return etree.parse(str(path), etree.HTMLParser(recover=True)), False


class EpubError(RuntimeError):
    pass


@dataclass
class EpubEstimate:
    blocks: int = 0
    chars: int = 0
    files: int = 0


@dataclass
class EpubStats:
    files: int = 0
    blocks: int = 0
    chars: int = 0
    failed_blocks: int = 0      # 翻譯失敗、維持原文的段落數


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
    """取區塊的可見文字。

    行內 code 的「內容」不翻，但它後面的 tail 仍屬於這一段，
    必須保留，否則 <p>Call <code>f()</code> to start.</p> 只會送出 "Call"。
    """
    parts = []
    skipping_root = None
    for node in el.iter():
        if not isinstance(node.tag, str):
            continue                       # 註解／PI
        if skipping_root is not None:
            # 還在被跳過的子樹裡：內容不取，但離開時要接回 tail
            if skipping_root in node.iterancestors() or node is skipping_root:
                if node.tail and node is not el:
                    parts.append(node.tail)
                continue
            skipping_root = None
        if _localname(node.tag) in SKIP_TAGS:
            skipping_root = node
            # 跳過內容，但保留它後面的文字
            if node.tail and node is not el:
                parts.append(node.tail)
            continue
        if node.text:
            parts.append(node.text)
        if node is not el and node.tail:
            parts.append(node.tail)
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def collect_blocks(root) -> list:
    """找出要翻譯的區塊，排除巢狀（例如 li 裡的 p 只取外層一次）。"""
    out = []
    chosen = set()                      # set 查找，長章節不會變成 O(n²)
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        if _localname(el.tag) not in BLOCK_TAGS:
            continue
        if _has_skipped_ancestor(el):
            continue
        # 若祖先已被選入，略過，避免重複翻譯同一段文字
        if any(id(a) in chosen for a in el.iterancestors()):
            continue
        if _block_text(el):
            out.append(el)
            chosen.add(id(el))
    return out


class EpubTranslator:
    # 連續這麼多批次都失敗就放棄，不要整本書跑完才說全部沒翻到
    MAX_CONSECUTIVE_FAILURES = 3
    # 被限流時的等待階梯（秒）。免費端點的冷卻是以分鐘計的，
    # 等幾秒就放棄會把前面幾百次請求的成果全部丟掉。
    RATE_LIMIT_WAITS = (60, 120, 300, 600)
    TRANSIENT_WAITS = (5, 15, 45)

    RETRY_AFTER_CAP = 3600          # 服務要求的等待最多採用 60 分鐘

    def __init__(self, backend, batch_size: int = 20,
                 progress=None, should_stop=None, sleep=None,
                 rate_limit_waits=None, output_mode: str = "bilingual"):
        self.backend = backend
        # 設定頁可調的等待階梯（秒）；沒給就用預設
        self.rate_limit_waits = tuple(rate_limit_waits or self.RATE_LIMIT_WAITS)
        self.batch_size = batch_size
        self.output_mode = "translated" if output_mode == "translated" else "bilingual"
        self.progress = progress or (lambda **kw: None)
        self.should_stop = should_stop or (lambda: False)
        self._sleep = sleep or time.sleep      # 測試可注入，不必真的等
        self.stats = EpubStats()
        self._consecutive_failures = 0

    def _wait(self, seconds: int, why: str) -> None:
        """分段睡眠，讓「取消」在等待期間仍然有效，並回報進度。"""
        self.progress(stage="waiting", seconds=seconds, reason=why)
        left = seconds
        while left > 0:
            if self.should_stop():
                raise EpubError("已取消")
            step = min(5, left)
            self._sleep(step)
            left -= step

    def _slow_down(self) -> None:
        """遇到限流就降速；這是被擋下之前的早期訊號。"""
        bk = getattr(self.backend, "backend", self.backend)
        rpm = getattr(bk, "rpm", None)
        if rpm and rpm > 10:
            bk.rpm = max(10, int(rpm * 0.5))
            log.info("降速：%d → %d RPM", rpm, bk.rpm)

    def _translate_chunk(self, chunk: list[str]) -> list[str]:
        """翻一批。

        致命錯誤立刻往上拋；429／5xx 退避重試並降速；
        其他錯誤記錄後留原文，連續失敗才中止。
        """
        rl = tr = 0
        while True:
            if self.should_stop():
                raise EpubError("已取消")
            try:
                out = self.backend.translate_batch(chunk)
                self._consecutive_failures = 0
                return out
            except FatalTranslationError:
                raise                       # 金鑰／網址錯誤：立刻停
            except RateLimitError as e:
                if rl >= len(self.rate_limit_waits):
                    raise
                self._slow_down()
                ra = getattr(e, "retry_after", None)
                if ra:
                    # 服務明確說了要等多久，就照它的（上限 60 分鐘）
                    wait = int(min(max(ra, 1), self.RETRY_AFTER_CAP))
                    why = "服務要求等待"
                else:
                    wait = self.rate_limit_waits[rl]
                    why = "被限流，等待冷卻"
                self._wait(wait, why)
                rl += 1
            except TransientError:
                if tr >= len(self.TRANSIENT_WAITS):
                    self._consecutive_failures += 1
                    if self._consecutive_failures >= self.MAX_CONSECUTIVE_FAILURES:
                        raise EpubError("伺服器持續無法回應，已中止")
                    return [""] * len(chunk)
                self._slow_down()
                self._wait(self.TRANSIENT_WAITS[tr], "伺服器暫時無法回應")
                tr += 1
            except Exception as e:          # noqa: BLE001
                log.warning("批次翻譯失敗：%s", e)
                self._consecutive_failures += 1
                if self._consecutive_failures >= self.MAX_CONSECUTIVE_FAILURES:
                    raise EpubError(
                        f"連續 {self._consecutive_failures} 批翻譯失敗，已中止：{e}"
                    ) from e
                return [""] * len(chunk)
        return [""] * len(chunk)

    # ---------- 事前估算 ----------
    def estimate(self, src: Path) -> EpubEstimate:
        """不翻譯，只算出規模，讓使用者先知道要花多久／多少錢。"""
        import tempfile
        src = Path(src)
        self._check_not_drm(src)
        work = Path(tempfile.mkdtemp())
        try:
            with zipfile.ZipFile(src) as z:
                z.extractall(work)
            est = EpubEstimate()
            for f in self._spine_files(work):
                try:
                    tree, _ = _parse_doc(f)
                except (OSError, etree.XMLSyntaxError):
                    continue
                root = tree.getroot()
                if root is None:
                    continue
                blocks = collect_blocks(root)
                if blocks:
                    est.files += 1
                est.blocks += len(blocks)
                est.chars += sum(len(_block_text(b)) for b in blocks)
            return est
        finally:
            shutil.rmtree(work, ignore_errors=True)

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
            if self.stats.blocks == 0:
                raise EpubError(
                    "沒有任何段落翻譯成功。請到設定頁檢查翻譯服務與金鑰。"
                )
            if self.output_mode != "translated":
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
        try:
            tree, was_xml = _parse_doc(path)
        except (OSError, etree.XMLSyntaxError) as e:
            log.warning("讀取失敗，略過 %s：%s", path.name, e)
            return
        if not was_xml:
            log.info("%s 不是合法 XML，改用容錯模式解析", path.name)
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
            got = self._translate_chunk(chunk)
            translated.extend(got)
            self.progress(stage="block",
                          current=min(i + self.batch_size, len(texts)),
                          total=len(texts), name=path.name)

        nsmap_xhtml = "{http://www.w3.org/1999/xhtml}"
        only_tr = self.output_mode == "translated"
        for el, orig, tr in zip(blocks, texts, translated):
            if not tr:
                self.stats.failed_blocks += 1
                continue
            if tr.strip() == orig.strip():
                continue
            if only_tr:
                # 僅譯文模式：保留圖片等媒體子元素，以譯文取代原文文字
                keep = [c for c in list(el)
                        if isinstance(c.tag, str) and _localname(c.tag) in ("img", "svg", "math")]
                for c in list(el):
                    if c not in keep:
                        el.remove(c)
                if keep:
                    el.text = None
                    for c in keep[:-1]:
                        c.tail = None
                    keep[-1].tail = tr
                else:
                    el.text = tr
            else:
                tag = _localname(el.tag)
                ns = nsmap_xhtml if el.tag.startswith("{http") else ""
                if tag in INSIDE_TAGS:
                    # 插在元素內部：表格不會多一欄、清單不會多一項
                    node = etree.SubElement(el, ns + "div")
                else:
                    # 標題用 p，避免多出一個目錄層級
                    out_tag = "p" if tag in HEADING_TAGS else tag
                    node = etree.Element(ns + out_tag)
                    el.addnext(node)
                node.set("class", "dt-translated")
                node.text = tr
            self.stats.blocks += 1
            self.stats.chars += len(orig)

        tree.write(str(path), encoding="utf-8",
                   xml_declaration=True, method="xml")
        self.stats.files += 1

    def _inject_css(self, work: Path, targets: list[Path]):
        css_path = work / "dt-bilingual.css"
        css_path.write_text(BILINGUAL_CSS, encoding="utf-8")
        for p in targets:
            try:
                tree, _ = _parse_doc(p)
            except (OSError, etree.XMLSyntaxError):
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
