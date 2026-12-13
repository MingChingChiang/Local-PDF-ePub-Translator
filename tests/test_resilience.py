"""限流韌性：長冷卻、可取消、降速、快取。"""
import sys, pathlib
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from engine.epub import EpubTranslator, EpubError
from engine.translators import RateLimitError, TransientError, FatalTranslationError
from engine.cache import TranslationCache, CachedBackend
sys.path.insert(0, str(ROOT / "tests"))
from fixtures import make_tricky

TMP = pathlib.Path("/private/tmp/claude-501/s/983689170709/scratchpad")
src = make_tricky(TMP / "res.epub")
fails = []
def check(label, got, want=True):
    ok = got == want
    print(("  PASS " if ok else "  FAIL ") + label)
    if not ok: print(f"      期望 {want!r} 實得 {got!r}"); fails.append(label)

print("1. 429 後會等『分鐘級』而非幾秒")
slept = []
class RL:
    def __init__(self): self.n = 0
    @property
    def usage(self): return type("U",(),{"requests":self.n})()
    def translate_batch(self, t):
        self.n += 1
        if self.n <= 2: raise RateLimitError("429")
        return [f"【譯】{x}" for x in t]
tr = EpubTranslator(RL(), sleep=lambda s: slept.append(s))
st = tr.translate(src, TMP / "res1.epub")
check("最終成功", st.blocks > 0)
check("總等待 ≥ 60 秒", sum(slept) >= 60)
print(f"      實際等待 {sum(slept)} 秒（階梯 {EpubTranslator.RATE_LIMIT_WAITS}）")

print("2. 等待期間仍可取消")
stop = {"v": False}
class Always:
    @property
    def usage(self): return type("U",(),{"requests":0})()
    def translate_batch(self, t): raise RateLimitError("429")
def slp(s): stop["v"] = True      # 第一次睡就按下取消
try:
    EpubTranslator(Always(), sleep=slp,
                   should_stop=lambda: stop["v"]).translate(src, TMP/"res2.epub")
    check("應中止", False)
except EpubError as e:
    check("取消有效（不必等完）", "取消" in str(e))

print("3. 限流會自動降速")
class RPM:
    rpm = 90
    def __init__(self): self.n = 0
    @property
    def usage(self): return type("U",(),{"requests":self.n})()
    def translate_batch(self, t):
        self.n += 1
        if self.n == 1: raise RateLimitError("429")
        return [f"【譯】{x}" for x in t]
b = RPM()
EpubTranslator(b, sleep=lambda s: None).translate(src, TMP/"res3.epub")
check("RPM 已調降", b.rpm < 90)
print(f"      90 → {b.rpm} RPM")

print("4. 5xx 視為暫時性，退避後重試")
class T5:
    def __init__(self): self.n = 0
    @property
    def usage(self): return type("U",(),{"requests":self.n})()
    def translate_batch(self, t):
        self.n += 1
        if self.n == 1: raise TransientError("500")
        return [f"【譯】{x}" for x in t]
t5 = T5()
st = EpubTranslator(t5, sleep=lambda s: None).translate(src, TMP/"res4.epub")
check("500 後成功", st.blocks > 0)

print("5. 致命錯誤不重試，立刻停")
calls = []
class Fatal:
    @property
    def usage(self): return type("U",(),{"requests":0})()
    def translate_batch(self, t):
        calls.append(1); raise FatalTranslationError("401")
try:
    EpubTranslator(Fatal(), sleep=lambda s: None).translate(src, TMP/"res5.epub")
    check("應拋錯", False)
except (FatalTranslationError, EpubError):
    check("只試一次，不浪費時間", len(calls) == 1)

print("6. 快取：重跑不再送出請求")
# 每次測試用獨立 scope，否則上一輪的快取會讓「第一次」沒有請求可送
import uuid
cache = TranslationCache(f"test-{uuid.uuid4()}", "zh-TW")
class Counting:
    def __init__(self): self.n = 0
    @property
    def usage(self): return type("U",(),{"requests":self.n})()
    def translate_batch(self, t):
        self.n += len(t); return [f"【譯】{x}" for x in t]
c1 = Counting(); cb1 = CachedBackend(c1, cache)
EpubTranslator(cb1).translate(src, TMP/"res6a.epub")
first = c1.n
c2 = Counting(); cb2 = CachedBackend(c2, cache)
EpubTranslator(cb2).translate(src, TMP/"res6b.epub")
check("第一次有送出請求", first > 0)
check("第二次完全命中快取", c2.n == 0)
check("命中數相符", cb2.hits == first)
print(f"      第一次 {first} 次請求 → 第二次 {c2.n} 次")

print()
print("全部通過 ✅" if not fails else f"{len(fails)} 項失敗 ❌")
sys.exit(1 if fails else 0)
