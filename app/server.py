"""本機 HTTP 伺服器：提供介面、接收檔案、回報翻譯進度。

只綁 127.0.0.1，並用隨機 token 驗證，避免同機其他程式打進來。
只用標準函式庫，不額外引入 web framework。
"""
from __future__ import annotations

import json
import mimetypes
import secrets
import shutil
import threading
import time
import traceback
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine import config as cfgmod
from engine.epub import EpubError, EpubTranslator
from engine import cache as cachemod
from engine.cache import CachedBackend, TranslationCache, book_id_for
from engine.translators import (RateLimitError, TransientError,
                                TranslationError, list_models, make_backend)

UI_DIR = Path(__file__).resolve().parent.parent / "ui"
WORK_DIR = Path.home() / "Documents" / "Document Translator"
TOKEN = secrets.token_urlsafe(24)

JOBS: dict[str, dict] = {}
JOBS_LOCK = threading.Lock()


def _new_job() -> str:
    jid = uuid.uuid4().hex[:12]
    with JOBS_LOCK:
        JOBS[jid] = {
            "id": jid, "state": "pending", "stage": "", "percent": 0.0,
            "message": "", "output": None, "error": None, "cancel": False,
            "blocks": 0, "requests": 0, "name": "",
        }
    return jid


def _update(jid: str, **kw):
    with JOBS_LOCK:
        if jid in JOBS:
            JOBS[jid].update(kw)


def _job(jid: str) -> dict | None:
    with JOBS_LOCK:
        j = JOBS.get(jid)
        return dict(j) if j else None


# 正在翻譯中的書（月清理不會刪掉它們的快取）
ACTIVE_BOOKS: set[str] = set()
_ACTIVE_LOCK = threading.Lock()
# 測試可注入假的 sleep，不必真的等好幾分鐘
_SLEEP = None


def purge_cache_if_due() -> list[str] | None:
    """距離上次清理滿 30 天，就刪掉 30 天沒動過的書的快取。"""
    with _ACTIVE_LOCK:
        active = set(ACTIVE_BOOKS)
    try:
        return cachemod.maybe_purge(active)
    except OSError as e:
        print(f"[快取] 清理失敗：{e}")
        return None


def start_maintenance(interval_hours: float = 6) -> None:
    """app 開著的期間定期檢查是否該清理（app 可能連開好幾週）。"""
    def loop():
        while True:
            purge_cache_if_due()
            time.sleep(interval_hours * 3600)
    threading.Thread(target=loop, daemon=True).start()


def run_epub_job(jid: str, src: Path, cfg: dict):
    book_id = None
    try:
        _update(jid, state="running", stage="準備中", percent=1.0)
        raw = make_backend(cfgmod.backend_config(cfg))
        # 快取：一本書一個檔。被限流或中途失敗後重跑時，已翻好的段落不再送出請求
        book_id = book_id_for(src)
        with _ACTIVE_LOCK:
            ACTIVE_BOOKS.add(book_id)
        cache = TranslationCache(
            service=str(cfg.get("service") or ""),
            target_lang=str(cfg.get("target_lang") or ""),
            model=str(cfg.get("model") or ""),
            book_id=book_id)
        backend = CachedBackend(raw, cache)

        def progress(**kw):
            stage = kw.get("stage")
            cur, tot = kw.get("current", 0), kw.get("total", 1) or 1
            if stage == "file":
                _update(jid, stage=f"翻譯檔案 {cur}/{tot}",
                        percent=min(99.0, cur / tot * 100),
                        message=kw.get("name", ""))
            elif stage == "block":
                _update(jid, message=f"{kw.get('name','')}：段落 {cur}/{tot}")
            elif stage == "waiting":
                # 讓使用者知道是在等冷卻，不是當掉了
                mins = max(1, round(kw.get("seconds", 0) / 60))
                _update(jid, stage=f"等待中（約 {mins} 分鐘）",
                        message=f"{kw.get('reason','')}，稍後自動繼續")

        def should_stop():
            j = _job(jid)
            return bool(j and j["cancel"])

        WORK_DIR.mkdir(parents=True, exist_ok=True)
        out = WORK_DIR / f"{src.stem}.bilingual.epub"
        n = 1
        while out.exists():
            out = WORK_DIR / f"{src.stem}.bilingual({n}).epub"
            n += 1

        tr = EpubTranslator(backend, batch_size=int(cfg.get("batch_size") or 20),
                            progress=progress, should_stop=should_stop,
                            sleep=_SLEEP,
                            rate_limit_waits=cfgmod.waits_seconds(cfg))
        stats = tr.translate(src, out)
        msg = f"{stats.files} 個檔案、{stats.blocks} 個段落"
        if stats.failed_blocks:
            msg += f"（{stats.failed_blocks} 段未翻譯，維持原文）"
        if backend.hits:
            msg += f"，{backend.hits} 段取自快取"
        if stats.failed_blocks == 0:
            # 完整翻完才刪：有失敗段落時保留，重跑只需補翻失敗的部分
            cache.delete()
            msg += "。已清除這本書的翻譯快取"
        else:
            msg += "。保留快取：重新選這本書只會補翻失敗的段落"
        _update(jid, state="done", percent=100.0, stage="完成",
                output=str(out), blocks=stats.blocks,
                failed_blocks=stats.failed_blocks,
                cached=backend.hits,
                requests=backend.usage.requests, message=msg)
    except (EpubError, TranslationError) as e:
        msg = str(e)
        # 限流／伺服器暫時性錯誤：已翻好的段落都在快取裡，告訴使用者重跑就會接續
        if isinstance(e, (RateLimitError, TransientError)):
            msg += "（已翻好的段落都已保存。稍後再選同一本書，會從中斷處繼續，不會重翻也不會重複計費。）"
        _update(jid, state="error", error=msg, stage="失敗")
    except Exception as e:                      # noqa: BLE001
        traceback.print_exc()
        _update(jid, state="error", error=f"未預期的錯誤：{e}", stage="失敗")
    finally:
        if book_id:
            with _ACTIVE_LOCK:
                ACTIVE_BOOKS.discard(book_id)
        shutil.rmtree(src.parent, ignore_errors=True)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    # ---------- helpers ----------
    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        # 介面檔案改版後不該讓瀏覽器拿到舊的快取
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, code: int, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode(),
                   "application/json; charset=utf-8")

    def _authed(self, q) -> bool:
        return (q.get("token", [""])[0] == TOKEN
                or self.headers.get("X-Token") == TOKEN)

    # ---------- GET ----------
    def do_HEAD(self):
        """WKWebView 會送 HEAD／OPTIONS，BaseHTTPRequestHandler 預設回 501。

        在瀏覽器裡看不到這個問題，是因為 Safari 不送這些請求；
        換成原生視窗之後才會踩到。
        """
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_OPTIONS(self):
        # 本機單一來源，不需要跨來源授權；回報允許的方法即可。
        self.send_response(204)
        self.send_header("Allow", "GET, HEAD, POST, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)

        if u.path in ("/", "/index.html"):
            html = (UI_DIR / "index.html").read_text(encoding="utf-8")
            # 佔位符必須恰好出現一次。先前用 "__TOKEN__" 同時當變數名稱與值，
            # replace() 把兩處都換掉，頁面拿到的是 window.<token> = "<token>"，
            # window.__TOKEN__ 從未被設定，所有 API 請求都帶著 "undefined"。
            placeholder = '"{{DT_TOKEN}}"'
            if html.count(placeholder) != 1:
                return self._json(500, {"error": "index.html 的 token 佔位符數量不對"})
            html = html.replace(placeholder, json.dumps(TOKEN))
            return self._send(200, html.encode(), "text/html; charset=utf-8")

        if u.path in ("/app.js", "/app.css"):
            f = UI_DIR / u.path.lstrip("/")
            if f.exists():
                ctype = ("text/javascript" if f.suffix == ".js" else "text/css")
                return self._send(200, f.read_bytes(), f"{ctype}; charset=utf-8")
            return self._json(404, {"error": "not found"})

        if not self._authed(q):
            return self._json(403, {"error": "bad token"})

        if u.path == "/api/config":
            c = cfgmod.load()
            base = cfgmod.normalize_base_url(c.get("base_url", ""))
            return self._json(200, {
                **{k: c[k] for k in ("service", "base_url", "model",
                                     "target_lang", "rpm", "batch_size",
                                     "system_prompt")},
                "rate_limit_waits": [s // 60 for s in cfgmod.waits_seconds(c)],
                "config_path": str(cfgmod.CONFIG_PATH).replace(str(Path.home()), "~", 1),
                "model_lists": cfgmod.load_model_lists(),
                # 不回傳 key 本身，只說有沒有
                "has_key": bool((c.get("api_keys") or {}).get(base)),
                "known_endpoints": sorted((c.get("api_keys") or {}).keys()),
                "output_dir": str(WORK_DIR),
            })

        if u.path == "/api/job":
            j = _job(q.get("id", [""])[0])
            return self._json(200, j) if j else self._json(404, {"error": "no job"})

        if u.path == "/api/reveal":
            j = _job(q.get("id", [""])[0])
            if j and j.get("output"):
                import subprocess
                subprocess.run(["open", "-R", j["output"]], check=False)
                return self._json(200, {"ok": True})
            return self._json(404, {"error": "no output"})

        return self._json(404, {"error": "not found"})

    # ---------- POST ----------
    def do_POST(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if not self._authed(q):
            return self._json(403, {"error": "bad token"})

        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""

        if u.path == "/api/config":
            try:
                incoming = json.loads(raw or b"{}")
            except json.JSONDecodeError:
                return self._json(400, {"error": "bad json"})
            c = cfgmod.load()
            for k in ("service", "base_url", "model", "target_lang",
                      "system_prompt"):
                if k in incoming:
                    c[k] = str(incoming[k])
            for k in ("rpm", "batch_size"):
                if k in incoming:
                    try:
                        c[k] = max(0, int(incoming[k]))
                    except (TypeError, ValueError):
                        pass
            if "rate_limit_waits" in incoming:
                try:
                    c["rate_limit_waits"] = cfgmod.parse_waits(incoming["rate_limit_waits"])
                except ValueError as e:
                    return self._json(400, {"error": str(e)})
            # API key 依 Base URL 分開存；空字串＝移除該端點的 key
            if "api_key" in incoming:
                base = cfgmod.normalize_base_url(c.get("base_url", ""))
                keys = dict(c.get("api_keys") or {})
                val = str(incoming["api_key"]).strip()
                if base:
                    if val:
                        keys[base] = val
                    else:
                        keys.pop(base, None)
                c["api_keys"] = keys
            try:
                cfgmod.save(c)
            except OSError as e:
                return self._json(500, {"error": f"儲存失敗：{e}"})
            return self._json(200, {"ok": True})

        if u.path == "/api/cancel":
            jid = q.get("id", [""])[0]
            _update(jid, cancel=True)
            return self._json(200, {"ok": True})

        if u.path == "/api/models":
            # 用畫面上的即時值（尚未儲存也能抓）；金鑰欄留空就用該端點已存的金鑰
            try:
                incoming = json.loads(raw or b"{}")
            except json.JSONDecodeError:
                return self._json(400, {"error": "bad json"})
            base = str(incoming.get("base_url") or "").strip()
            key = str(incoming.get("api_key") or "").strip()
            if not key:
                key = (cfgmod.load().get("api_keys") or {}).get(cfgmod.normalize_base_url(base), "")
            try:
                models = list_models(base, key)
            except TranslationError as e:
                return self._json(502, {"error": str(e)})
            if models:
                try:
                    cfgmod.save_model_list(base, models)
                except OSError:
                    pass
            # 只回傳模型名稱，絕不回傳金鑰
            return self._json(200, {"models": models})

        if u.path == "/api/reveal_config":
            import subprocess
            target = cfgmod.CONFIG_PATH if cfgmod.CONFIG_PATH.exists() else cfgmod.CONFIG_DIR
            cfgmod.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            subprocess.run(["open", "-R", str(target)], check=False)
            return self._json(200, {"ok": True})

        if u.path == "/api/translate":
            name = q.get("name", ["book.epub"])[0]
            safe = Path(name).name or "book.epub"
            if not safe.lower().endswith(".epub"):
                return self._json(400, {"error": "目前只支援 .epub（PDF 製作中）"})
            if not raw:
                return self._json(400, {"error": "沒有收到檔案內容"})

            tmp = WORK_DIR / ".incoming" / uuid.uuid4().hex
            tmp.mkdir(parents=True, exist_ok=True)
            src = tmp / safe
            src.write_bytes(raw)

            jid = _new_job()
            _update(jid, name=safe)
            threading.Thread(target=run_epub_job,
                             args=(jid, src, cfgmod.load()),
                             daemon=True).start()
            return self._json(200, {"id": jid})

        return self._json(404, {"error": "not found"})


def serve(port: int = 0):
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    return httpd, httpd.server_address[1]


if __name__ == "__main__":
    mimetypes.init()
    httpd, port = serve(0)
    print(f"http://127.0.0.1:{port}/?token={TOKEN}", flush=True)
    httpd.serve_forever()
