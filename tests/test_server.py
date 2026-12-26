"""伺服器 API 測試：用假後端，不打真實翻譯服務。"""
import sys, json, time, threading, pathlib, urllib.request, urllib.error
import os as _os, tempfile as _tf
# 必須在 import 任何 app／engine 模組之前：設定與快取都導向暫存目錄，
# 測試不讀寫使用者真正的設定檔（含 API key）與翻譯快取
_os.environ.setdefault("DT_CONFIG_DIR", _tf.mkdtemp(prefix="dt-cfg-test-"))
_os.environ.setdefault("DT_CACHE_DIR", _tf.mkdtemp(prefix="dt-cache-test-"))
# 不碰使用者真正的 PDF 引擎資料夾（首次會下載約 325 MB）
_os.environ.setdefault("DT_PDF_ENGINE_HOME", _tf.mkdtemp(prefix="dt-pdfeng-test-"))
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
S.WORK_DIR = pathlib.Path(_tf.mkdtemp(prefix="dt-out-test-"))
_TMP = pathlib.Path(_tf.mkdtemp(prefix="dt-srv-test-"))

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
S.cfgmod.CONFIG_PATH = _TMP / "cfg.toml"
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

print("5. 不支援的格式被拒（ePub、PDF 以外）")
code, body = req("/api/translate?name=x.docx", b"xx", ctype="application/octet-stream")
check("拒絕 docx", code, 400)
check("訊息說明支援 epub 與 pdf", all(k in json.loads(body)["error"].lower() for k in ("epub", "pdf")), True)

print("6. 完整翻譯流程")
sys.path.insert(0, str(ROOT / "tests"))
from make_epub import build
src = build(_TMP / "srv.epub")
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

print("7b. HTML 完整翻譯流程")
html_bytes = b"<!DOCTYPE html><html><body><h1>Guide</h1><p>Hello <code>world</code>.</p></body></html>"
code, body = req("/api/translate?name=notes.html", html_bytes,
                 ctype="application/octet-stream")
check("接受 .html", code, 200)
jid_ht = json.loads(body)["id"]
state_ht = None
for _ in range(100):
    time.sleep(0.1)
    st_ht = json.loads(req(f"/api/job?id={jid_ht}")[1])
    state_ht = st_ht["state"]
    if state_ht in ("done", "error"): break
check("HTML 工作完成", state_ht, "done")
ht_out = pathlib.Path(st_ht["output"]) if st_ht.get("output") else None
check("輸出 .bilingual.html", bool(ht_out and ht_out.exists() and ht_out.name.endswith(".bilingual.html")), True)
ht_text = ht_out.read_text(encoding="utf-8") if ht_out and ht_out.exists() else ""
check("HTML 雙語內容正確且含內嵌樣式",
      "【譯】Guide" in ht_text and "dt-translated" in ht_text and "<code>world</code>" in ht_text, True)

print("7c. 僅譯文模式（mode=translated）")
code, body = req("/api/translate?name=notes.html&mode=translated", html_bytes,
                 ctype="application/octet-stream")
check("接受 mode=translated", code, 200)
jid_tr = json.loads(body)["id"]
state_tr = None
for _ in range(100):
    time.sleep(0.1)
    st_tr = json.loads(req(f"/api/job?id={jid_tr}")[1])
    state_tr = st_tr["state"]
    if state_tr in ("done", "error"): break
check("僅譯文工作完成", state_tr, "done")
tr_out = pathlib.Path(st_tr["output"]) if st_tr.get("output") else None
check("輸出 .translated.html", bool(tr_out and tr_out.exists() and tr_out.name.endswith(".translated.html")), True)
tr_text = tr_out.read_text(encoding="utf-8") if tr_out and tr_out.exists() else ""
check("僅譯文內容不含原文標題",
      "<h1>【譯】Guide</h1>" in tr_text and "<h1>Guide</h1>" not in tr_text, True)

print("8. 未知路徑 404")
check("404", req("/api/nope")[0], 404)

print("9. 重新整理模型清單（GET /models）")
import http.server
SECRET = "sk-test-not-real-123"
seen_auth = []
class ModelsStub(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        seen_auth.append(self.headers.get("Authorization"))
        if self.path == "/v1/models":
            if self.headers.get("Authorization") != f"Bearer {SECRET}":
                self.send_response(401); self.end_headers(); return
            body = json.dumps({"data": [{"id": "models/gemini-b"}, {"id": "gpt-a"},
                                        {"id": "text-embedding-3"}, {"id": "gpt-a"}]}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.end_headers(); self.wfile.write(body); return
        self.send_response(404); self.end_headers()
stub = http.server.ThreadingHTTPServer(("127.0.0.1", 0), ModelsStub)
threading.Thread(target=stub.serve_forever, daemon=True).start()
STUB = f"http://127.0.0.1:{stub.server_port}/v1"

def models(body):
    st, b = req("/api/models", json.dumps(body).encode())
    return st, json.loads(b or b"{}"), b
st, d, rawb = models({"base_url": STUB, "api_key": SECRET})
check("帶金鑰抓得到", st, 200)
check("去重、排序、去掉 models/ 前綴、排除嵌入模型", d.get("models"), ["gemini-b", "gpt-a"])
check("回應不含金鑰", SECRET.encode() in rawb, False)
st, d, _ = models({"base_url": STUB, "api_key": ""})
check("沒金鑰 → 401 轉成看得懂的訊息", (st, "金鑰無效" in d.get("error", "")), (502, True))
# 先存金鑰，再用空白金鑰欄抓 → 應沿用已存的
req("/api/config", json.dumps({"service": "openai-compatible", "base_url": STUB + "/",
                               "api_key": SECRET}).encode())
st, d, _ = models({"base_url": STUB, "api_key": ""})
check("金鑰欄留空 → 沿用這個端點已存的金鑰", (st, d.get("models")), (200, ["gemini-b", "gpt-a"]))
st, d, _ = models({"base_url": f"http://127.0.0.1:{stub.server_port}/other"})
check("端點沒有 /models → 提示手動輸入", (st, "手動輸入" in d.get("error", "")), (502, True))
st, d, _ = models({"base_url": "http://127.0.0.1:9/v1"})
check("連不上 → 提示檢查 Base URL", (st, "無法連線" in d.get("error", "")), (502, True))
st, d, _ = models({"base_url": ""})
check("沒填 Base URL", (st, "Base URL" in d.get("error", "")), (502, True))
st, b = req("/api/config")
c = json.loads(b)
check("清單記在設定裡，下次開設定頁不必重抓",
      c.get("model_lists", {}).get(STUB.lower()), ["gemini-b", "gpt-a"])
check("清單檔不含金鑰",
      SECRET in (S.cfgmod.CONFIG_DIR / "model-lists.json").read_text(encoding="utf-8"), False)
check("/api/config 也不回傳金鑰", SECRET.encode() in b, False)
stub.shutdown()

print("\n10b. 不提供簡體中文")
from engine import config as _cfg
st, body = req("/api/config", json.dumps({"target_lang": "zh-CN"}).encode(), method="POST")
check("送出簡體中文會改存成台灣繁體中文", _cfg.load()["target_lang"], "zh-TW")
_cfg.CONFIG_PATH.write_text(_cfg.CONFIG_PATH.read_text().replace('target_lang = "zh-TW"', 'target_lang = "zh-CN"'))
check("舊設定檔裡的簡體中文讀出來是台灣繁體中文", _cfg.load()["target_lang"], "zh-TW")
check("語言選單沒有簡體中文", "zh-CN" in (ROOT / "ui" / "index.html").read_text(), False)
check("其他語言照常可選", (req("/api/config", json.dumps({"target_lang": "ja"}).encode(), method="POST")[0], _cfg.load()["target_lang"]), (200, "ja"))
req("/api/config", json.dumps({"target_lang": "zh-TW"}).encode(), method="POST")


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
