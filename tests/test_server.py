"""伺服器 API 測試：用假後端，不打真實翻譯服務。"""
import sys, json, time, threading, pathlib, urllib.request, urllib.error
import os as _os, tempfile as _tf
# 必須在 import 任何 app／engine 模組之前：設定與快取都導向暫存目錄，
# 測試不讀寫使用者真正的設定檔（含 API key）與翻譯快取
_os.environ.setdefault("DT_CONFIG_DIR", _tf.mkdtemp(prefix="dt-cfg-test-"))
_os.environ.setdefault("DT_CACHE_DIR", _tf.mkdtemp(prefix="dt-cache-test-"))
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 攔截 make_backend，避免測試打真實網路
import engine.translators as T
class FakeBackend:
    def __init__(self): self.usage = T.Usage()
    def translate_batch(self, texts):
        self.usage.requests += 1
        return [f"【譯】{t}" for t in texts]
T.make_backend = lambda cfg: FakeBackend()

import app.server as S
S.make_backend = T.make_backend
# 輸出改到暫存區，不污染 ~/Documents
S.WORK_DIR = pathlib.Path("/private/tmp/claude-501/s/983689170709/scratchpad/outdir")

httpd, port = S.serve(0)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{port}"
TOK = S.TOKEN

fails = []
def check(label, got, want):
    ok = got == want
    print(("  PASS " if ok else "  FAIL ") + label)
    if not ok:
        print(f"      期望: {want!r}\n      實得: {got!r}"); fails.append(label)

def req(path, data=None, method=None, token=TOK, ctype="application/json"):
    url = f"{BASE}{path}" + ("&" if "?" in path else "?") + f"token={token}"
    r = urllib.request.Request(url, data=data, method=method or ("POST" if data else "GET"))
    if data: r.add_header("Content-Type", ctype)
    try:
        with urllib.request.urlopen(r, timeout=20) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()

print("1. 首頁與靜態資源")
code, body = req("/")
check("首頁 200", code, 200)
check("token 已注入（不是佔位字串）", b"__TOKEN__" in body and TOK.encode() not in body, False)
check("app.js 可取得", req("/app.js")[0], 200)

print("2. token 驗證")
check("錯誤 token 被擋", req("/api/config", token="wrong")[0], 403)
check("正確 token 可用", req("/api/config")[0], 200)

print("3. 設定讀寫")
S.cfgmod.CONFIG_PATH = pathlib.Path("/private/tmp/claude-501/s/983689170709/scratchpad/cfg.toml")
S.cfgmod.CONFIG_DIR = S.cfgmod.CONFIG_PATH.parent
code, _ = req("/api/config", json.dumps({
    "service": "openai-compatible", "base_url": "https://api.x.ai/v1",
    "model": "grok-4", "api_key": "sk-secret-123", "rpm": 10}).encode())
check("儲存成功", code, 200)
code, body = req("/api/config")
c = json.loads(body)
check("model 存回", c["model"], "grok-4")
check("has_key 為真", c["has_key"], True)
check("金鑰不會回傳到前端", "sk-secret-123" in body.decode(), False)

print("4. 設定檔權限（含 API key，不可被其他使用者讀）")
import os, stat
mode = stat.S_IMODE(os.stat(S.cfgmod.CONFIG_PATH).st_mode)
check("權限 0600", oct(mode), "0o600")

print("5. 非 epub 被拒")
code, body = req("/api/translate?name=x.pdf", b"xx", ctype="application/octet-stream")
check("拒絕 pdf", code, 400)
check("訊息提到 epub", "epub" in json.loads(body)["error"].lower(), True)

print("6. 完整翻譯流程")
sys.path.insert(0, str(ROOT / "tests"))
from make_epub import build
src = build("/private/tmp/claude-501/s/983689170709/scratchpad/srv.epub")
code, body = req("/api/translate?name=srv.epub", src.read_bytes(),
                 ctype="application/octet-stream")
check("接受 epub", code, 200)
jid = json.loads(body)["id"]
state = None
for _ in range(100):
    time.sleep(0.15)
    st = json.loads(req(f"/api/job?id={jid}")[1])
    state = st["state"]
    if state in ("done", "error"): break
check("工作完成", state, "done")
check("有輸出檔", pathlib.Path(st["output"]).exists() if st.get("output") else False, True)
check("有翻譯區塊", st["blocks"] > 0, True)

print("7. 輸出檔是合法 ePub")
import zipfile
with zipfile.ZipFile(st["output"]) as z:
    check("mimetype 置首未壓縮",
          z.namelist()[0] == "mimetype" and
          z.getinfo("mimetype").compress_type == zipfile.ZIP_STORED, True)

print("8. 未知路徑 404")
check("404", req("/api/nope")[0], 404)

httpd.shutdown()
print()
# --- WKWebView 會送、瀏覽器不會送的請求 ---
def test_head_and_options():
    """原生視窗用 WKWebView，它會送 HEAD／OPTIONS。

    BaseHTTPRequestHandler 預設對這兩者回 501，在 Safari 裡看不出來，
    換成原生視窗才會踩到。
    """
    import http.client
    httpd, port = S.serve(0)
    import threading
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.request("HEAD", "/"); r = c.getresponse(); r.read()
        assert r.status == 200, f"HEAD / 回了 {r.status}（應為 200）"
        c.request("OPTIONS", "/api/config"); r = c.getresponse(); r.read()
        assert r.status in (200, 204), f"OPTIONS 回了 {r.status}"
        print("  PASS HEAD / → 200")
        print("  PASS OPTIONS /api/config → 204")
    finally:
        httpd.shutdown()

print("\n11. WKWebView 的 HEAD／OPTIONS 不會回 501")
test_head_and_options()


print("全部通過 ✅" if not fails else f"有 {len(fails)} 項失敗 ❌")
sys.exit(1 if fails else 0)
