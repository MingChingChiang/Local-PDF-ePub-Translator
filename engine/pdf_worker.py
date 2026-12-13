"""PDF 翻譯工作行程（由 app/server.py 以子行程啟動，一個工作一個行程）。

為什麼獨立成行程：
- BabelDOC 內部會再開子行程（multiprocessing spawn），也會載入 onnxruntime；
  放在 GUI 行程裡，當掉會帶走整個 app。
- 「取消」直接結束這個行程群組即可，不必等 BabelDOC 自己停。

輸入：stdin 一個 JSON（含 API 金鑰，所以不走命令列參數，`ps` 看不到）。
輸出：stdout 每行一個 JSON 事件：
  {"type":"stage","text":...,"percent":...}
  {"type":"waiting","seconds":...,"reason":...}
  {"type":"done","dual":...,"mono":...,"paragraphs":n,"failed":n,"hits":n,"requests":n}
  {"type":"error","kind":"scanned|rate_limit|transient|fatal|other","message":...}

BabelDOC 的快取與下載物都在 HOME/.cache/babeldoc；server 啟動本行程時把 HOME
指到 app 專屬資料夾，所以不會寫進使用者的 ~/.cache。翻譯快取不用 BabelDOC 的，
而是和 ePub 共用 engine/cache.py（一本書一個檔、翻完即刪、每月清理）。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

_out_lock = threading.Lock()


def emit(**ev) -> None:
    with _out_lock:
        sys.stdout.write(json.dumps(ev, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def die(kind: str, message: str, code: int = 3) -> None:
    """回報錯誤後立刻結束。

    不能只拋例外：BabelDOC 會吞掉單一段落的例外繼續翻下一段，
    被限流時每一段都會再走一次完整的等待階梯，等上好幾個小時。
    """
    emit(type="error", kind=kind, message=message)
    os._exit(code)


def _watch_parent() -> None:
    """app 結束（包括當掉）時，這個行程也跟著結束，不留孤兒行程。"""
    parent = os.getppid()
    while True:
        time.sleep(1)
        if os.getppid() != parent:
            os._exit(1)


def _die_pdf_error(err) -> None:
    """BabelDOC 的錯誤轉成看得懂的訊息。掃描檔有時被判為掃描、有時是「沒有段落」。"""
    text = str(err)
    if (type(err).__name__ == "ScannedPDFError" or "Scanned PDF" in text
            or "contains no paragraphs" in text):
        die("no_text", "這個 PDF 沒有可翻譯的文字層（多半是掃描影像），無法翻譯")
    die("pdf", f"PDF 處理失敗：{type(err).__name__}: {text}" if isinstance(err, Exception)
        else f"PDF 處理失敗：{text}")


STAGE_NAMES = {
    "Parse PDF and Create Intermediate Representation": "解析 PDF",
    "DetectScannedFile": "檢查是否為掃描檔",
    "Parse Page Layout": "分析版面",
    "Parse Paragraphs": "辨識段落",
    "Parse Formulas and Styles": "辨識公式與樣式",
    "Remove Char Descent": "整理文字",
    "Translate Paragraphs": "翻譯段落",
    "Typesetting": "排版",
    "Add Fonts": "加入字型",
    "Generate drawing instructions": "產生頁面",
    "Subset font": "精簡字型",
    "Save PDF": "儲存 PDF",
}


def main() -> None:
    job = json.loads(sys.stdin.read())
    sys.path.insert(0, str(ROOT))
    threading.Thread(target=_watch_parent, daemon=True).start()

    from engine import cache as cachemod
    # 用 server 傳來的實際路徑（本行程的 HOME 被改過，不能自己用 Path.home() 推）
    cachemod.CACHE_DIR = Path(job["cache_dir"])
    cachemod.BOOKS_DIR = cachemod.CACHE_DIR / "books"
    cachemod.LEGACY_DB = Path(job["legacy_db"])

    from engine.cache import CachedBackend, TranslationCache
    from engine.epub import EpubError, EpubTranslator
    from engine.translators import (FatalTranslationError, RateLimitError,
                                    TransientError, make_backend)

    bcfg = job["backend"]
    raw = make_backend(bcfg)
    backend = CachedBackend(raw, TranslationCache(
        service=bcfg.get("service", ""), target_lang=bcfg.get("target_lang", ""),
        model=bcfg.get("model", ""), book_id=job["book_id"]))

    def progress(**kw):
        if kw.get("stage") == "waiting":
            emit(type="waiting", seconds=kw.get("seconds", 0), reason=kw.get("reason", ""))

    # 重試／等待／降速的邏輯與 ePub 完全相同，直接沿用那一份（取消由 server 結束本行程）
    retry = EpubTranslator(backend, progress=progress,
                           rate_limit_waits=job.get("rate_limit_waits") or None)

    stats = {"paragraphs": 0, "failed": 0}
    lock = threading.Lock()

    try:
        emit(type="stage", text="載入 PDF 引擎", percent=1)
        from babeldoc.format.pdf.high_level import async_translate, init as bd_init
        from babeldoc.format.pdf.translation_config import (TranslationConfig,
                                                            WatermarkOutputMode)
        from babeldoc.translator.translator import BaseTranslator
    except Exception as e:                                   # noqa: BLE001
        die("fatal", f"PDF 引擎無法載入：{e}")

    class AppTranslator(BaseTranslator):
        name = "doc-translator"

        def __init__(self):
            # ignore_cache=True：不用 BabelDOC 自己的快取，改用 engine/cache.py
            super().__init__("en", bcfg.get("target_lang", "zh-TW"), True)

        def do_translate(self, text, rate_limit_params=None):
            if not text or not text.strip():
                return text
            with lock:                      # 一次一段，對免費端點最溫和
                stats["paragraphs"] += 1
                try:
                    out = retry._translate_chunk([text])[0]
                except RateLimitError as e:
                    die("rate_limit", str(e))
                except TransientError as e:
                    die("transient", str(e))
                except FatalTranslationError as e:
                    die("fatal", str(e))
                except EpubError as e:      # 連續失敗太多次
                    die("failures", str(e))
                if not out:
                    stats["failed"] += 1
                    return text             # 留原文
                return out

        def do_llm_translate(self, text, rate_limit_params=None):
            # 不走 BabelDOC 的 LLM 模式：所有請求都要經過上面那套重試與快取
            raise NotImplementedError

    # 首次使用：下載排版模型與字型（約 325 MB，只需一次）
    assets_ready = Path.home() / ".cache" / "babeldoc" / ".doc-translator-assets-ok"
    if not assets_ready.exists():
        emit(type="stage", percent=2,
             text="首次使用 PDF：下載排版模型與字型（約 325 MB，只需一次）")
        try:
            from babeldoc.assets.assets import warmup
            warmup()
        except Exception as e:                               # noqa: BLE001
            die("fatal", f"下載 PDF 排版模型失敗，請確認網路連線後再試一次（{e}）")
        assets_ready.parent.mkdir(parents=True, exist_ok=True)
        assets_ready.touch()

    # 譯文固定用 Iansui（芫荽），做法見 engine/pdf_font.py。只用在繁體中文：
    # 這時 BabelDOC 的 script 字型是 LXGW WenKai TC，排完再逐字換成 Iansui
    from engine import pdf_font
    from babeldoc.assets.embedding_assets_metadata import get_font_family
    target_lang = bcfg.get("target_lang", "zh-TW")
    font_src = pdf_font.find_font()
    use_iansui = (font_src is not None and
                  get_font_family(target_lang)["script"][:1] == [pdf_font.SOURCE_FONT_FILE])
    if font_src is None:
        print("找不到 Iansui 字型，改用 BabelDOC 預設字型", file=sys.stderr)

    out_dir = Path(job["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    bd_init()
    cfg = TranslationConfig(
        # script 模式：譯文全部用同一套字型排版，之後才能整套換成 Iansui
        primary_font_family="script" if use_iansui else None,
        translator=AppTranslator(),
        input_file=job["src"],
        lang_in="en",
        lang_out=target_lang,
        doc_layout_model=None,
        output_dir=out_dir,
        working_dir=out_dir / ".work",
        qps=1,
        pool_max_workers=1,                 # 單執行緒：不對共用 IP 同時發多個請求
        term_pool_max_workers=1,
        auto_extract_glossary=False,        # 這需要 LLM 模式，關掉
        watermark_output_mode=WatermarkOutputMode.NoWatermark,
    )

    def apply_iansui(paths) -> dict:
        """回傳給 server 顯示：ok＝換好了（kept＝Iansui 沒有、用文楷的字數）；
        none＝輸出裡沒有要換的字（例如全部段落都沒翻成）；failed＝換失敗、維持文楷。"""
        emit(type="stage", text="套用 Iansui 字型", percent=99)
        from babeldoc.const import get_cache_file_path
        try:
            swapper = pdf_font.GlyphSwapper(
                font_src, get_cache_file_path(pdf_font.SOURCE_FONT_FILE, "fonts"))
            swapped = kept = 0
            for p in paths:
                if p:
                    st = swapper.apply(Path(p))
                    print(f"Iansui：{Path(p).name} 換了 {st['swapped']} 個字形，"
                          f"{st['kept']} 個 Iansui 沒有、保留原字形", file=sys.stderr)
                    swapped, kept = max(swapped, st["swapped"]), max(kept, st["kept"])
            return {"status": "ok" if swapped else "none", "kept": kept}
        except Exception as e:                               # noqa: BLE001
            # 換字型失敗不該讓整份翻譯作廢：保留 BabelDOC 原本的輸出（LXGW 文楷）
            print(f"套用 Iansui 失敗，保留原字型：{type(e).__name__}: {e}", file=sys.stderr)
            return {"status": "failed", "error": f"{type(e).__name__}: {e}"}

    async def run():
        async for ev in async_translate(cfg):
            t = ev.get("type")
            if t in ("progress_start", "progress_update"):
                name = STAGE_NAMES.get(ev.get("stage", ""), "處理中")
                pct = ev.get("overall_progress")
                text = name
                if ev.get("stage") == "Translate Paragraphs" and ev.get("stage_total"):
                    text = f"{name} {ev.get('stage_current', 0)}/{ev['stage_total']}"
                emit(type="stage", text=text,
                     percent=None if pct is None else max(3.0, min(99.0, float(pct))))
            elif t == "error":
                err = ev.get("error")
                _die_pdf_error(err)
            elif t == "finish":
                r = ev["translate_result"]
                dual = str(getattr(r, "dual_pdf_path", "") or "")
                mono = str(getattr(r, "mono_pdf_path", "") or "")
                font = apply_iansui([dual, mono]) if use_iansui else None
                emit(type="done", dual=dual, mono=mono, font=font,
                     paragraphs=stats["paragraphs"], failed=stats["failed"],
                     hits=backend.hits, requests=raw.usage.requests)
                # BabelDOC 在 finish 之後不會自己結束串流（pdf2zh-next 也是在這裡 break）
                return

    try:
        asyncio.run(run())
    except SystemExit:
        raise
    except Exception as e:                                   # noqa: BLE001
        _die_pdf_error(e)
    sys.stdout.flush()
    os._exit(0)     # BabelDOC 的背景執行緒／行程池可能還在，直接結束


if __name__ == "__main__":
    main()
