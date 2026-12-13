"""限流韌性：長冷卻、可取消、降速、快取。"""
import sys, pathlib, os, tempfile
# 必須在 import engine.cache 之前設定，否則會寫進使用者真正的快取
os.environ["DT_CACHE_DIR"] = tempfile.mkdtemp(prefix="dt-cache-test-")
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
# 用真實的 GoogleFreeBackend 子類別，確保 rpm 真的存在於正式程式碼中
from engine.translators import GoogleFreeBackend
class RPM(GoogleFreeBackend):
    def __init__(self):
        super().__init__(target_lang="zh-TW", rpm=90)
        self.n = 0
    def translate_batch(self, t):
        self.n += 1
        if self.n == 1: raise RateLimitError("429")
        return [f"【譯】{x}" for x in t]
b = RPM()
check("真實後端有 rpm 屬性", b.rpm, 90)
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

print("5b. 真實後端的速率控制路徑可用（不經 mock）")
# 先前的 mock 蓋掉了 translate_batch，使 _pace() 從未被執行，
# 結果 _next_slot 缺失的錯誤直到真的連線才爆出來。這裡直接走真實路徑。
from engine.translators import GoogleFreeBackend as _G
_b = _G(target_lang="zh-TW", rpm=600)
try:
    _b._pace(); _b._pace()
    check("_pace() 可連續呼叫", True)
except AttributeError as e:
    check(f"_pace() 失敗：{e}", False)
_b.rpm = 300
try:
    _b._pace()
    check("降速後 _pace() 仍可用", True)
except AttributeError as e:
    check(f"降速後失敗：{e}", False)
check("rpm 讀回正確", _b.rpm, 300)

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

print("7. Google 批次中途被限流：已翻好的段落不會重送")
# 用真正的 GoogleFreeBackend 子類別，確保 one_request_per_segment 來自正式程式碼
from collections import Counter
class FlakyGoogle(GoogleFreeBackend):
    def __init__(self):
        super().__init__(target_lang="zh-TW", rpm=0)
        self.sent = Counter(); self.calls = 0
    def translate_batch(self, texts):
        out = []
        for t in texts:
            self.calls += 1
            if self.calls == 4:                 # 第 4 個請求被限流一次
                raise RateLimitError("429")
            self.sent[t] += 1
            out.append(f"【譯】{t}")
        return out
fg = FlakyGoogle()
cb = CachedBackend(fg, TranslationCache(f"g-{uuid.uuid4()}", "zh-TW"))
st = EpubTranslator(cb, batch_size=20, sleep=lambda s: None).translate(src, TMP / "res7.epub")
dup = {t: n for t, n in fg.sent.items() if n > 1}
check("全部段落都翻完", st.blocks > 0 and st.failed_blocks == 0)
check("沒有任何段落被送兩次", len(dup), 0)
print(f"      成功請求 {sum(fg.sent.values())} 次，段落 {len(fg.sent)} 個")

print()
print("全部通過 ✅" if not fails else f"{len(fails)} 項失敗 ❌")
sys.exit(1 if fails else 0)
