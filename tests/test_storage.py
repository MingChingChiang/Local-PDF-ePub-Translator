"""設定存放位置、每本書的快取（完成後刪除、月清理）、等待階梯與 Retry-After。

全部在暫存目錄進行，不碰使用者真正的設定檔與快取。
翻譯工作走真正的 run_epub_job，不是直接呼叫內部函式——
先前幾次 mock 自己長出屬性造成假通過，這裡盡量走正式程式路徑。
"""
import os, sys, tempfile, pathlib, shutil, sqlite3, stat, time, hashlib
os.environ["DT_CONFIG_DIR"] = tempfile.mkdtemp(prefix="dt-cfg-test-")
os.environ["DT_CACHE_DIR"] = tempfile.mkdtemp(prefix="dt-cache-test-")
os.environ["DT_PDF_ENGINE_HOME"] = tempfile.mkdtemp(prefix="dt-pdfeng-test-")
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tests"))

from engine import config as cfgmod, cache as cachemod
from engine.translators import RateLimitError, GoogleFreeBackend, Usage
import app.server as S
from fixtures import make_tricky

TMP = pathlib.Path(tempfile.mkdtemp(prefix="dt-storage-test-"))
S.WORK_DIR = TMP / "out"
fails = []
def check(label, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + label + ("" if ok or not detail else f"  （{detail}）"))
    if not ok: fails.append(label)

FIXTURE = make_tricky(TMP / "book.epub")

def run_job(backend, cfg_over=None, sleep=None):
    """經由正式的 run_epub_job 跑一次，回傳 (job, book_id)。"""
    d = TMP / "incoming" / os.urandom(4).hex(); d.mkdir(parents=True)
    src = d / "book.epub"; shutil.copy(FIXTURE, src)
    bid = cachemod.book_id_for(src)
    cfg = cfgmod.load(); cfg.update(cfg_over or {})
    S.make_backend = lambda c: backend
    S._SLEEP = sleep
    jid = S._new_job()
    S.run_epub_job(jid, src, cfg)
    return S._job(jid), bid

def book_db(bid): return cachemod.BOOKS_DIR / f"{bid}.db"

class Good:
    def __init__(self): self.usage = Usage(); self.sent = []
    def translate_batch(self, t):
        self.sent += t; self.usage.requests += len(t)
        return [f"【譯】{x}" for x in t]

# ------------------------------------------------------------------
print("1. 設定從舊位置搬到 app 專屬資料夾")
legacy = TMP / "legacy-config"; legacy.mkdir()
(legacy / "config.toml").write_text(
    'service = "openai-compatible"\n\n[api_keys]\n"https://a" = "k1"\n"https://b" = "k2"\n',
    encoding="utf-8")
os.chmod(legacy / "config.toml", 0o644)
cfgmod.LEGACY_DIR = legacy
check("新位置原本沒有檔案", not cfgmod.CONFIG_PATH.exists())
check("migrate_legacy 回報有搬", cfgmod.migrate_legacy() is True)
check("新位置有設定檔", cfgmod.CONFIG_PATH.exists())
check("舊檔已不存在（搬移，不是複製：金鑰不會兩處都有）", not (legacy / "config.toml").exists())
check("空的舊資料夾已移除", not legacy.exists())
check("設定檔權限 0600", stat.S_IMODE(os.stat(cfgmod.CONFIG_PATH).st_mode) == 0o600)
check("資料夾權限 0700", stat.S_IMODE(os.stat(cfgmod.CONFIG_DIR).st_mode) == 0o700)
c = cfgmod.load()
check("金鑰數量不變（2 把）", len(c["api_keys"]) == 2)
check("再呼叫一次不做事", cfgmod.migrate_legacy() is False)
check("load() 本身不會去搬舊檔", "migrate" not in cfgmod.load.__code__.co_names)

print("2. 等待階梯存進設定檔、讀得回來、亂填會被擋")
c["rate_limit_waits"] = [3, 7]; cfgmod.save(c)
check("存讀一致", cfgmod.load()["rate_limit_waits"] == [3, 7])
check("設定檔裡看得到", "rate_limit_waits = [3, 7]" in cfgmod.CONFIG_PATH.read_text(encoding="utf-8"))
check("中文逗號也可以", cfgmod.parse_waits("1，2、5") == [1, 2, 5])
for bad in ("", "0", "61", "a, b", "1,2,3,4,5,6,7,8,9"):
    try: cfgmod.parse_waits(bad); ok = False
    except ValueError: ok = True
    check(f"拒絕不合法的 {bad!r}", ok)
check("檔案被手動改壞時退回預設", cfgmod.waits_seconds({"rate_limit_waits": "x"}) == (60, 120, 300, 600))
c["rate_limit_waits"] = [1, 2, 5, 10]; cfgmod.save(c)

print("3. 整本翻完（沒有失敗）→ 刪掉這本書的快取")
job, bid = run_job(Good(), {"service": "google-free", "model": ""})
check("工作完成", job["state"] == "done", job.get("error") or "")
check("這本書的快取檔已刪除", not book_db(bid).exists())
check("訊息告知已清除", "已清除這本書的翻譯快取" in (job.get("message") or ""))

print("4. 有段落翻譯失敗 → 保留快取（重跑只補翻失敗的）")
class Half(Good):
    def __init__(self): super().__init__(); self.n = 0
    def translate_batch(self, t):
        self.n += 1
        if self.n % 2 == 0: raise RuntimeError("偶發失敗")
        return super().translate_batch(t)
job, bid = run_job(Half(), {"batch_size": 2})
check("工作完成但有失敗段落", job["state"] == "done" and job.get("failed_blocks", 0) > 0, str(job.get("message")))
check("快取檔保留", book_db(bid).exists())
book_db(bid).unlink()

print("5. 被限流而中止 → 保留快取，並提示可接續")
class Limited(Good):
    def translate_batch(self, t):
        if self.usage.requests >= 3: raise RateLimitError("429")
        return super().translate_batch(t)
job, bid = run_job(Limited(), {"batch_size": 1, "rate_limit_waits": [1]}, sleep=lambda s: None)
check("工作以錯誤結束", job["state"] == "error")
check("快取檔保留", book_db(bid).exists())
check("錯誤訊息說明會從中斷處繼續", "從中斷處繼續" in (job.get("error") or ""))
check("工作結束後不再列為進行中", bid not in S.ACTIVE_BOOKS)

print("6. 升級前存在舊共用快取的進度，新版仍接得上")
book_db(bid).unlink()
cachemod.LEGACY_DB.parent.mkdir(parents=True, exist_ok=True)
con = sqlite3.connect(cachemod.LEGACY_DB)
con.execute("CREATE TABLE IF NOT EXISTS t (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
probe = cachemod.TranslationCache("google-free", "zh-TW", "", book_id="probe")
from engine.epub import EpubTranslator
texts = []
class Collect(Good):
    def translate_batch(self, t): texts.extend(t); return super().translate_batch(t)
EpubTranslator(Collect()).translate(FIXTURE, TMP / "collect.epub")
for t in texts:
    con.execute("INSERT OR REPLACE INTO t VALUES (?,?)", (probe._key(t), f"【舊快取】{t}"))
con.commit(); con.close(); probe.delete()
g = Good()
job, bid = run_job(g, {"service": "google-free", "target_lang": "zh-TW", "model": ""})
check("全部取自舊快取，0 次請求", g.usage.requests == 0, f"送了 {g.usage.requests} 次")
check("完成且訊息有快取命中", job["state"] == "done" and "取自快取" in (job.get("message") or ""))

print("7. 月清理：刪掉 30 天沒動過的書，保留最近的與進行中的")
cachemod.BOOKS_DIR.mkdir(parents=True, exist_ok=True)
old_ts = time.time() - 31 * 86400
for name in ("old", "recent", "active"):
    p = cachemod.BOOKS_DIR / f"{name}.db"; p.write_bytes(b"x")
    if name != "recent": os.utime(p, (old_ts, old_ts))
os.utime(cachemod.LEGACY_DB, (old_ts, old_ts))
removed = cachemod.purge_old(active={"active"})
check("舊的書被刪", not (cachemod.BOOKS_DIR / "old.db").exists())
check("最近的書保留", (cachemod.BOOKS_DIR / "recent.db").exists())
check("進行中的書即使很舊也保留", (cachemod.BOOKS_DIR / "active.db").exists())
check("過期的舊共用快取被刪", not cachemod.LEGACY_DB.exists())

print("8. 清理頻率：每 30 天一次")
if cachemod.PURGE_MARK.exists(): cachemod.PURGE_MARK.unlink()
now = time.time()
check("第一次會執行", cachemod.maybe_purge(now=now) is not None)
check("隔天不會再執行", cachemod.maybe_purge(now=now + 86400) is None)
check("滿 30 天會再執行", cachemod.maybe_purge(now=now + 30 * 86400 + 1) is not None)

print("9. 設定的等待階梯真的被翻譯流程採用")
slept = []
class Always429(Good):
    def translate_batch(self, t): raise RateLimitError("429")
job, _ = run_job(Always429(), {"rate_limit_waits": [1, 2]}, sleep=slept.append)
check("依設定等 1 分 + 2 分 = 180 秒", sum(slept) == 180, f"實際 {sum(slept)} 秒")
check("等完兩次後放棄", job["state"] == "error")

print("10. 服務有給 Retry-After 時照服務的")
slept = []
class RetryAfter(Good):
    def __init__(self): super().__init__(); self.first = True
    def translate_batch(self, t):
        if self.first: self.first = False; raise RateLimitError("429", retry_after=7)
        return super().translate_batch(t)
job, _ = run_job(RetryAfter(), {"rate_limit_waits": [10]}, sleep=slept.append)
check("等 7 秒（不是設定的 10 分鐘）", sum(slept) == 7, f"實際 {sum(slept)} 秒")
check("之後完成", job["state"] == "done")
slept = []
class HugeRetry(RetryAfter):
    def translate_batch(self, t):
        if self.first: self.first = False; raise RateLimitError("429", retry_after=999999)
        return Good.translate_batch(self, t)
run_job(HugeRetry(), {}, sleep=slept.append)
check("服務要求太久時最多等 60 分鐘", sum(slept) == 3600, f"實際 {sum(slept)} 秒")

S._SLEEP = None
shutil.rmtree(TMP, ignore_errors=True)
print()
print("全部通過 ✅" if not fails else f"有 {len(fails)} 項失敗 ❌")
sys.exit(1 if fails else 0)
