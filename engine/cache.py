"""翻譯快取：一本書一個資料庫。

- 被限流或中斷後重跑，已翻好的段落直接取用，不再送出請求。
- 書完整翻完（沒有失敗段落）就刪掉那本書的資料庫。
- 每 30 天清一次：刪掉 30 天沒動過的書（中斷後久未接續的）。

為什麼一本書一個檔：舊版是所有書共用一個 translations.db，索引是文字雜湊，
無法只刪掉某一本書的內容。舊的共用檔仍會被唯讀查詢，查到就複製到新檔，
所以升級前存下的進度不會遺失；它不再被寫入，30 天後由月清理移除。
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
import time
from pathlib import Path

# 測試用 DT_CACHE_DIR 指到暫存目錄，避免寫進使用者的快取
_TEST_DIR = os.environ.get("DT_CACHE_DIR")
CACHE_DIR = Path(_TEST_DIR or Path.home() / "Library" / "Caches" / "Document Translator")
BOOKS_DIR = CACHE_DIR / "books"
# 舊版共用快取（只讀）。測試時指向暫存目錄，不會讀到使用者的資料
LEGACY_DB = (CACHE_DIR / "legacy-translations.db") if _TEST_DIR else \
    Path.home() / ".cache" / "document-translator" / "translations.db"
PURGE_MARK = CACHE_DIR / ".last_purge"
MAX_AGE_DAYS = 30


def book_id_for(path: Path) -> str:
    """以檔案內容（而非檔名）識別一本書：每次上傳都存到不同的暫存路徑。"""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:32]


class TranslationCache:
    def __init__(self, service: str, target_lang: str, model: str = "",
                 book_id: str = "default"):
        BOOKS_DIR.mkdir(parents=True, exist_ok=True)
        self.book_id = book_id
        self.path = BOOKS_DIR / f"{book_id}.db"
        # 同一段原文在不同服務／語言／模型下的譯文不同，要分開存
        self.scope = f"{service}|{target_lang}|{model}"
        self._local = threading.local()
        self.legacy_hits = 0
        with self._conn() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS t (
                           k TEXT PRIMARY KEY, v TEXT NOT NULL)""")

    def _conn(self):
        if not hasattr(self._local, "c"):
            self._local.c = sqlite3.connect(self.path, timeout=10)
        return self._local.c

    def _key(self, text: str) -> str:
        # 與舊版相同的鍵，才能直接查舊的共用快取
        return hashlib.sha256(f"{self.scope}\x00{text}".encode()).hexdigest()

    def _legacy_get(self, key: str) -> str | None:
        if not LEGACY_DB.exists():
            return None
        try:
            c = sqlite3.connect(f"file:{LEGACY_DB}?mode=ro", uri=True, timeout=5)
            try:
                row = c.execute("SELECT v FROM t WHERE k=?", (key,)).fetchone()
            finally:
                c.close()
        except sqlite3.Error:
            return None
        return row[0] if row else None

    def get(self, text: str) -> str | None:
        key = self._key(text)
        row = self._conn().execute("SELECT v FROM t WHERE k=?", (key,)).fetchone()
        if row:
            return row[0]
        old = self._legacy_get(key)
        if old is not None:
            self.legacy_hits += 1
            self.set(text, old)          # 搬到這本書自己的檔案
        return old

    def set(self, text: str, translation: str) -> None:
        if not translation:
            return
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO t (k,v) VALUES (?,?)",
                      (self._key(text), translation))

    def stats(self) -> int:
        return self._conn().execute("SELECT COUNT(*) FROM t").fetchone()[0]

    def delete(self) -> None:
        """刪掉這本書的快取檔（書已完整翻完時呼叫）。"""
        c = getattr(self._local, "c", None)
        if c is not None:
            c.close()
            del self._local.c
        for suffix in ("", "-journal", "-wal", "-shm"):
            try:
                os.remove(f"{self.path}{suffix}")
            except FileNotFoundError:
                pass


def purge_old(active: set[str] = frozenset(), now: float | None = None,
              max_age_days: int = MAX_AGE_DAYS) -> list[str]:
    """刪掉超過 max_age_days 沒有更動的書（進行中的工作不刪）。回傳刪掉的檔名。"""
    now = time.time() if now is None else now
    cutoff = now - max_age_days * 86400
    removed = []
    if BOOKS_DIR.exists():
        for db in BOOKS_DIR.glob("*.db"):
            if db.stem in active:
                continue
            if db.stat().st_mtime < cutoff:
                for suffix in ("", "-journal", "-wal", "-shm"):
                    try:
                        os.remove(f"{db}{suffix}")
                    except FileNotFoundError:
                        pass
                removed.append(db.name)
    if LEGACY_DB.exists() and LEGACY_DB.stat().st_mtime < cutoff:
        LEGACY_DB.unlink()
        removed.append(LEGACY_DB.name)
        try:
            LEGACY_DB.parent.rmdir()
        except OSError:
            pass
    return removed


def maybe_purge(active: set[str] = frozenset(), now: float | None = None) -> list[str] | None:
    """距離上次清理滿 30 天才清。回傳刪掉的檔名；還沒到期回傳 None。"""
    now = time.time() if now is None else now
    if PURGE_MARK.exists() and now - PURGE_MARK.stat().st_mtime < MAX_AGE_DAYS * 86400:
        return None
    removed = purge_old(active, now)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    PURGE_MARK.touch()
    os.utime(PURGE_MARK, (now, now))
    return removed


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
