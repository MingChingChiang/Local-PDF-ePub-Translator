"""後端測試：用 mock HTTP 伺服器，不打真實 API。"""
import json, sys, threading, http.server, socketserver, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from engine.translators import OpenAICompatBackend, GoogleFreeBackend, TranslationError

STATE = {"mode": "ok", "seen": []}

class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        n = int(self.headers.get("content-length", 0))
        body = json.loads(self.rfile.read(n) or "{}")
        STATE["seen"].append(body)
        mode = STATE["mode"]
        if mode == "no_json_format" and "response_format" in body:
            self.send_response(400); self.end_headers()
            self.wfile.write(b'{"error":"response_format unsupported"}'); return
        if mode == "unauthorized":
            self.send_response(401); self.end_headers(); self.wfile.write(b"{}"); return
        segs = json.loads(body["messages"][-1]["content"]).get("segments") \
               if body["messages"][-1]["content"].startswith("{") else None
        if segs is None:                      # 逐句模式
            content = "【單句】" + body["messages"][-1]["content"]
        elif mode == "count_mismatch":
            content = json.dumps({"t": ["只回一個"]}, ensure_ascii=False)
        elif mode == "thinking":
            content = "<think>想一下</think>" + json.dumps(
                {"t": [f"譯:{s}" for s in segs]}, ensure_ascii=False)
        else:
            content = json.dumps({"t": [f"譯:{s}" for s in segs]}, ensure_ascii=False)
        out = json.dumps({"choices": [{"message": {"content": content}}]}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(out)))
        self.end_headers(); self.wfile.write(out)

srv = socketserver.TCPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_address[1]}/v1"

def mk(**kw):
    return OpenAICompatBackend(base_url=BASE, model="m", api_key="k", **kw)

fails = []
def check(label, got, want):
    ok = got == want
    print(("  PASS " if ok else "  FAIL ") + label)
    if not ok:
        print(f"      期望: {want!r}\n      實得: {got!r}"); fails.append(label)

print("1. 批次翻譯")
STATE["mode"] = "ok"
check("兩段", mk().translate_batch(["a", "b"]), ["譯:a", "譯:b"])

print("2. 空白字串原樣保留（不浪費請求）")
check("含空白", mk().translate_batch(["a", "   ", "b"]), ["譯:a", "   ", "譯:b"])

print("3. 數量不符 → 退回逐句")
STATE["mode"] = "count_mismatch"
r = mk().translate_batch(["x", "y"])
check("逐句結果", r, ["【單句】x", "【單句】y"])

print("4. 思考型模型的 <think> 被清掉")
STATE["mode"] = "thinking"
check("stripThink", mk().translate_batch(["q"]), ["譯:q"])

print("5. 端點不支援 response_format → 自動重試")
STATE["mode"] = "no_json_format"; STATE["seen"].clear()
try:
    r = mk().translate_batch(["z"])
    retried = any("response_format" not in b for b in STATE["seen"])
    check("有不帶 response_format 的重試", retried, True)
except Exception as e:
    check("不應拋例外", f"例外 {e}", "成功")

print("6. 401 給清楚訊息")
STATE["mode"] = "unauthorized"
try:
    mk().translate_batch(["z"]); check("應拋錯", "沒拋", "TranslationError")
except TranslationError as e:
    check("401 訊息", "401" in str(e), True)

print("7. Base URL 正規化（誤填完整路徑也能用）")
b = OpenAICompatBackend(base_url=BASE + "/chat/completions/", model="m")
check("去掉 /chat/completions", b.base_url, BASE)

print("8. 無 API key 時不送 Authorization")
check("headers", "Authorization" in OpenAICompatBackend(
    base_url=BASE, model="m", api_key="")._headers(), False)

print("9. 用量統計")
STATE["mode"] = "ok"
bk = mk(); bk.translate_batch(["abc", "de"])
check("requests>0", bk.usage.requests > 0, True)

print("10. 預設提示詞可正常組出（含 PDF 格式標記的保留說明）")
try:
    sp = OpenAICompatBackend(base_url=BASE, model="m").system_prompt
    check("提示詞提到保留 <b1>／{v1} 標記", "<b1>" in sp and "{v1}" in sp, True)
except Exception as e:        # .format() 遇到大括號會丟 KeyError
    check(f"提示詞組不出來：{e!r}", False, True)

srv.shutdown()
print()
print("全部通過 ✅" if not fails else f"有 {len(fails)} 項失敗 ❌")
sys.exit(1 if fails else 0)
