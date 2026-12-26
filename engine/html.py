"""HTML 翻譯：支援雙語對照（譯文插在原文下方）與僅譯文模式，保留原始排版與樣式。

輸出為單一自給自足的 HTML 檔（雙語模式直接內嵌 <style>），
可用瀏覽器或 Finder 快速預覽直接開啟。
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path

from lxml import etree

from engine.translators import (FatalTranslationError, RateLimitError,
                                TransientError)

log = logging.getLogger(__name__)

# 會被翻譯的區塊元素
BLOCK_TAGS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "dd", "dt",
              "blockquote", "figcaption", "td", "th", "caption", "summary"}
# 容器標籤：若 div 底下沒有任何區塊／容器子元素且本身有文字，才把該葉節點 div 視為段落
CONTAINER_TAGS = BLOCK_TAGS | {"div", "section", "article", "main", "header",
                               "footer", "nav", "aside", "ul", "ol", "dl",
                               "table", "thead", "tbody", "tfoot", "tr",
                               "figure", "details", "form", "fieldset"}
# 這些標籤若在旁邊插入同類兄弟節點會破壞結構，改為插在元素「內部」
INSIDE_TAGS = {"td", "th", "li", "dt", "dd", "caption", "figcaption", "summary"}
# 標題插在旁邊會多出一個大綱層級，改用 p
HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
# 這些底下的文字一律不動
SKIP_TAGS = {"script", "style", "pre", "code", "kbd", "samp", "svg", "math",
             "noscript", "textarea", "template"}

BILINGUAL_CSS = """
/* 由 Document Translator 加入 */
.dt-translated {
  color: #1a5490;
  margin-top: .25em;
  margin-bottom: .75em;
}
.dt-translated[data-dt-failed="1"] { color: #a33; }
"""


class HtmlError(RuntimeError):
    pass


@dataclass
class HtmlStats:
    blocks: int = 0
    chars: int = 0
    failed_blocks: int = 0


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
    """取區塊的可見文字；跳過行內 code 等元素的內容，但保留後面的 tail。"""
    parts = []
    skipping_root = None
    for node in el.iter():
        if not isinstance(node.tag, str):
            continue
        if skipping_root is not None:
            if skipping_root in node.iterancestors() or node is skipping_root:
                if node.tail and node is not el:
                    parts.append(node.tail)
                continue
            skipping_root = None
        if _localname(node.tag) in SKIP_TAGS:
            skipping_root = node
            if node.tail and node is not el:
                parts.append(node.tail)
            continue
        if node.text:
            parts.append(node.text)
        if node is not el and node.tail:
            parts.append(node.tail)
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def _has_translatable_text(text: str) -> bool:
    stripped = re.sub(r"[\s0-9.,;:!?()\[\]{}<>/\\|@#$%^&*_+=\-~`\"']+", "", text)
    return bool(stripped)


def collect_blocks(root) -> list:
    """找出 body 內要翻譯的區塊，排除巢狀（避免重複翻譯同一段文字）。"""
    # 只掃描 <body>（找不到 body 時退回整個文件，例如 HTML 片段）
    scope = root
    for el in root.iter():
        if isinstance(el.tag, str) and _localname(el.tag) == "body":
            scope = el
            break

    out = []
    chosen = set()
    for el in scope.iter():
        if not isinstance(el.tag, str):
            continue
        tag = _localname(el.tag)
        if tag in BLOCK_TAGS:
            pass
        elif tag == "div":
            # 只有「葉節點 div」（裡面沒有任何區塊或容器子元素）才當成段落處理
            if any(isinstance(d.tag, str) and _localname(d.tag) in CONTAINER_TAGS
                   for d in el.iterdescendants()):
                continue
        else:
            continue
        if _has_skipped_ancestor(el):
            continue
        if any(id(a) in chosen for a in el.iterancestors()):
            continue
        txt = _block_text(el)
        if txt and _has_translatable_text(txt):
            out.append(el)
            chosen.add(id(el))
    return out


class HtmlTranslator:
    MAX_CONSECUTIVE_FAILURES = 3
    RATE_LIMIT_WAITS = (60, 120, 300, 600)
    TRANSIENT_WAITS = (5, 15, 45)
    RETRY_AFTER_CAP = 3600

    def __init__(self, backend, batch_size: int = 20,
                 progress=None, should_stop=None, sleep=None,
                 rate_limit_waits=None, output_mode: str = "bilingual"):
        self.backend = backend
        self.rate_limit_waits = tuple(rate_limit_waits or self.RATE_LIMIT_WAITS)
        self.batch_size = batch_size
        self.output_mode = "translated" if output_mode == "translated" else "bilingual"
        self.progress = progress or (lambda **kw: None)
        self.should_stop = should_stop or (lambda: False)
        self._sleep = sleep or time.sleep
        self.stats = HtmlStats()
        self._consecutive_failures = 0

    def _wait(self, seconds: int, why: str) -> None:
        self.progress(stage="waiting", seconds=seconds, reason=why)
        left = seconds
        while left > 0:
            if self.should_stop():
                raise HtmlError("已取消")
            step = min(5, left)
            self._sleep(step)
            left -= step

    def _slow_down(self) -> None:
        bk = getattr(self.backend, "backend", self.backend)
        rpm = getattr(bk, "rpm", None)
        if rpm and rpm > 10:
            bk.rpm = max(10, int(rpm * 0.5))
            log.info("降速：%d → %d RPM", rpm, bk.rpm)

    def _translate_chunk(self, chunk: list[str]) -> list[str]:
        rl = tr = 0
        while True:
            if self.should_stop():
                raise HtmlError("已取消")
            try:
                out = self.backend.translate_batch(chunk)
                self._consecutive_failures = 0
                return out
            except FatalTranslationError:
                raise
            except RateLimitError as e:
                if rl >= len(self.rate_limit_waits):
                    raise
                self._slow_down()
                ra = getattr(e, "retry_after", None)
                if ra:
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
                        raise HtmlError("伺服器持續無法回應，已中止")
                    return [""] * len(chunk)
                self._slow_down()
                self._wait(self.TRANSIENT_WAITS[tr], "伺服器暫時無法回應")
                tr += 1
            except Exception as e:          # noqa: BLE001
                log.warning("批次翻譯失敗：%s", e)
                self._consecutive_failures += 1
                if self._consecutive_failures >= self.MAX_CONSECUTIVE_FAILURES:
                    raise HtmlError(
                        f"連續 {self._consecutive_failures} 批翻譯失敗，已中止：{e}"
                    ) from e
                return [""] * len(chunk)
        return [""] * len(chunk)

    @staticmethod
    def _inject_style(root) -> None:
        """在 <head> 內嵌雙語樣式，讓輸出 HTML 單檔就能正確預覽。"""
        head = None
        for el in root.iter():
            if isinstance(el.tag, str) and _localname(el.tag) == "head":
                head = el
                break
        if head is None:
            head = etree.Element("head")
            root.insert(0, head)
        # 確保有 UTF-8 charset 宣告，避免瀏覽器直接開本機檔案時中文亂碼
        has_charset = any(
            isinstance(m.tag, str) and _localname(m.tag) == "meta"
            and (m.get("charset") or "charset" in (m.get("content") or "").lower())
            for m in head
        )
        if not has_charset:
            meta = etree.Element("meta")
            meta.set("charset", "UTF-8")
            head.insert(0, meta)
        style = etree.SubElement(head, "style")
        style.set("data-dt-bilingual", "1")
        style.text = BILINGUAL_CSS

    @staticmethod
    def _ensure_utf8_meta(root) -> None:
        head = None
        for el in root.iter():
            if isinstance(el.tag, str) and _localname(el.tag) == "head":
                head = el
                break
        if head is None:
            return
        has_charset = any(
            isinstance(m.tag, str) and _localname(m.tag) == "meta"
            and (m.get("charset") or "charset" in (m.get("content") or "").lower())
            for m in head
        )
        if not has_charset:
            meta = etree.Element("meta")
            meta.set("charset", "UTF-8")
            head.insert(0, meta)

    def translate_html(self, content: str, name: str = "document.html") -> str:
        """翻譯 HTML 字串，回傳雙語對照或僅譯文 HTML。"""
        parser = etree.HTMLParser(recover=True)
        root = etree.fromstring(content.encode("utf-8"), parser=parser)
        if root is None:
            raise HtmlError("無法解析這份 HTML 檔案")

        blocks = collect_blocks(root)
        if not blocks:
            raise HtmlError("這份 HTML 沒有可翻譯的文字內容")

        texts = [_block_text(b) for b in blocks]
        total = len(texts)
        self.progress(stage="block", current=0, total=total, name=name)

        translated: list[str] = []
        for start in range(0, total, self.batch_size):
            if self.should_stop():
                raise HtmlError("已取消")
            chunk = texts[start:start + self.batch_size]
            got = self._translate_chunk(chunk)
            translated.extend(got)
            self.progress(stage="block", current=min(start + self.batch_size, total),
                          total=total, name=name)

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
                if tag in INSIDE_TAGS:
                    node = etree.SubElement(el, "div")
                else:
                    out_tag = "p" if tag in HEADING_TAGS else tag
                    node = etree.Element(out_tag)
                    el.addnext(node)
                node.set("class", "dt-translated")
                node.text = tr
            self.stats.blocks += 1
            self.stats.chars += len(orig)

        if self.stats.blocks == 0 and self.stats.failed_blocks > 0:
            raise HtmlError("沒有任何段落翻譯成功。請到設定頁檢查翻譯服務與金鑰。")

        if only_tr:
            self._ensure_utf8_meta(root)
        else:
            self._inject_style(root)

        html_out = etree.tostring(root, encoding="unicode", method="html")
        return "<!DOCTYPE html>\n" + html_out + "\n"

    def translate(self, src: Path, dst: Path) -> HtmlStats:
        src, dst = Path(src), Path(dst)
        if not src.is_file():
            raise HtmlError(f"找不到檔案：{src}")
        raw_bytes = src.read_bytes()
        try:
            content = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError:
            # 有些舊網頁是 latin-1 或其他編碼，先退回 cp1252 / latin-1 避免直接失敗
            try:
                content = raw_bytes.decode("big5")
            except UnicodeDecodeError:
                content = raw_bytes.decode("latin-1")

        out_html = self.translate_html(content, name=src.name)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(out_html, encoding="utf-8")
        return self.stats
