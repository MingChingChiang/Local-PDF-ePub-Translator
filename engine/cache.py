"""翻譯快取：同一段文字只翻一次。

這是「分章翻譯」能真正解決問題的關鍵——被擋下之後重跑，
已經翻好的段落直接從快取取出，不會再送出請求。
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
from pathlib import Path

# 測試用 DT_CACHE_DIR 指到暫存目錄，避免把測試資料寫進使用者的快取
CACHE_DIR = Path(os.environ.get("DT_CACHE_DIR")
                 or Path.home() / ".cache" / "document-translator")


class TranslationCache:
    def __init__(self, service: str, target_lang: str, model: str = ""):
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        self.path = CACHE_DIR / "translations.db"
        # 同一段原文在不同服務／語言／模型下的譯文不同，要分開存
        self.scope = f"{service}|{target_lang}|{model}"
        self._local = threading.local()
        with self._conn() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS t (
                           k TEXT PRIMARY KEY, v TEXT NOT NULL)""")

    def _conn(self):
        if not hasattr(self._local, "c"):
            self._local.c = sqlite3.connect(self.path, timeout=10)
        return self._local.c

    def _key(self, text: str) -> str:
        return hashlib.sha256(f"{self.scope}\x00{text}".encode()).hexdigest()

    def get(self, text: str) -> str | None:
        row = self._conn().execute(
            "SELECT v FROM t WHERE k=?", (self._key(text),)).fetchone()
        return row[0] if row else None

    def set(self, text: str, translation: str) -> None:
        if not translation:
            return
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO t (k,v) VALUES (?,?)",
                      (self._key(text), translation))

    def stats(self) -> int:
        return self._conn().execute("SELECT COUNT(*) FROM t").fetchone()[0]


class CachedBackend:
    """包住任何後端，加上快取。未命中的才送出請求。"""

    def __init__(self, backend, cache: TranslationCache):
        self.backend = backend
        self.cache = cache
        self.hits = 0
        self.misses = 0

    @property
    def usage(self):
        return self.backend.usage

    def translate_batch(self, texts: list[str]) -> list[str]:
        out: list[str | None] = [None] * len(texts)
        todo_idx, todo_txt = [], []
        for i, t in enumerate(texts):
            if not t.strip():
                out[i] = t
                continue
            hit = self.cache.get(t)
            if hit is not None:
                out[i] = hit
                self.hits += 1
            else:
                todo_idx.append(i)
                todo_txt.append(t)
        if todo_txt and getattr(self.backend, "one_request_per_segment", False):
            # 逐段送、逐段存：第 15 段被限流時，前 14 段已經在快取裡，
            # 重試不會再送一次（重送會加重負載，讓限流更嚴重）。
            for i, src in zip(todo_idx, todo_txt):
                tr = self.backend.translate_batch([src])[0]
                self.misses += 1
                out[i] = tr
                if tr:
                    self.cache.set(src, tr)
        elif todo_txt:
            got = self.backend.translate_batch(todo_txt)
            self.misses += len(todo_txt)
            for i, src, tr in zip(todo_idx, todo_txt, got):
                out[i] = tr
                if tr:
                    self.cache.set(src, tr)
        return [x if x is not None else "" for x in out]
