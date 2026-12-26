"""用真正的 WKWebView（和 app 同一個引擎）載入頁面，讓頁面自己的 api() 打伺服器。

先前的伺服器測試直接拿 Python 裡的 TOKEN 去打 API，從沒檢查過「頁面
實際拿到什麼」，所以 token 佔位符被替換錯、HEAD/OPTIONS 回 501 這兩個
只在 app 裡出現的錯誤都沒被抓到。這個測試補上那一段。
"""
import base64, json, sys, threading, time, pathlib
import os as _os, tempfile as _tf
# 必須在 import 任何 app／engine 模組之前：設定與快取都導向暫存目錄，
# 測試不讀寫使用者真正的設定檔（含 API key）與翻譯快取
_os.environ.setdefault("DT_CONFIG_DIR", _tf.mkdtemp(prefix="dt-cfg-test-"))
_os.environ.setdefault("DT_CACHE_DIR", _tf.mkdtemp(prefix="dt-cache-test-"))
# 不碰使用者真正的 PDF 引擎資料夾（首次會下載約 325 MB）
_os.environ.setdefault("DT_PDF_ENGINE_HOME", _tf.mkdtemp(prefix="dt-pdfeng-test-"))
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tests"))

from AppKit import NSApplication, NSApplicationActivationPolicyProhibited
from Foundation import NSURL, NSURLRequest, NSRunLoop, NSDate, NSMakeRect
from WebKit import WKWebView, WKWebViewConfiguration, WKContentWorld
import app.server as S
import tempfile
# 上傳會寫進 WORK_DIR；測試改用暫存目錄，不要寫進使用者的「文件翻譯器」資料夾
S.WORK_DIR = pathlib.Path(tempfile.mkdtemp(prefix="dt-webview-test-"))
from fixtures import make_tricky

# 只測「視窗 → 伺服器」這段，不要真的去打翻譯服務
started = []
def fake_job(jid, src, cfg):
    started.append((src, cfg.get("output_mode")))
    S._update(jid, state="done", stage="完成", percent=100.0)
S.run_epub_job = fake_job
started_pdf = []
def fake_pdf_job(jid, src, cfg):
    started_pdf.append(src)
    S._update(jid, state="done", stage="完成", percent=100.0)
S.run_pdf_job = fake_pdf_job
started_html = []
def fake_html_job(jid, src, cfg):
    started_html.append(src)
    S._update(jid, state="done", stage="完成", percent=100.0)
S.run_html_job = fake_html_job

fails = []
def check(label, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + label + (f"  ({detail})" if detail and not ok else ""))
    if not ok: fails.append(label)

def pump(cond, timeout=15):
    end = time.time() + timeout
    while not cond() and time.time() < end:
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.05))
    return cond()

NSApplication.sharedApplication().setActivationPolicy_(NSApplicationActivationPolicyProhibited)
httpd, port = S.serve(0)
threading.Thread(target=httpd.serve_forever, daemon=True).start()

web = WKWebView.alloc().initWithFrame_configuration_(
    NSMakeRect(0, 0, 800, 600), WKWebViewConfiguration.alloc().init())
# 和 gui.py 一樣：網址帶 token 載入
web.loadRequest_(NSURLRequest.requestWithURL_(
    NSURL.URLWithString_(f"http://127.0.0.1:{port}/?token={S.TOKEN}")))
pump(lambda: not web.isLoading(), 15)

def run_js(body, args=None):
    box = {}
    def done(result, error):
        box["r"], box["e"] = result, error
    web.callAsyncJavaScript_arguments_inFrame_inContentWorld_completionHandler_(
        body, args or {}, None, WKContentWorld.pageWorld(), done)
    pump(lambda: "r" in box or "e" in box, 20)
    if box.get("e"):
        return {"jsError": str(box["e"].localizedDescription())}
    return json.loads(box.get("r") or "{}")

print("1. 頁面拿到的 token")
r = run_js("return JSON.stringify({t: (typeof TOKEN === 'string') ? TOKEN : String(TOKEN)})")
check("頁面上的 TOKEN 等於伺服器的 TOKEN", r.get("t") == S.TOKEN,
      "頁面拿到 " + repr(r.get("t"))[:20])

print("2. 頁面自己的 api() 讀設定")
r = run_js("const x = await api('/api/config'); return JSON.stringify({s: x.status})")
check("GET /api/config → 200", r.get("s") == 200, str(r))

print("3. 頁面自己的 api() 上傳 ePub（和拖放／選檔走同一條路）")
data = base64.b64encode(make_tricky(pathlib.Path(_tf.mkdtemp()) / "wv.epub").read_bytes()).decode()
r = run_js("""
  const bin = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
  const x = await api('/api/translate?name=' + encodeURIComponent('測試 書.epub'),
    {method: 'POST', headers: {'Content-Type': 'application/octet-stream'}, body: bin});
  let j = {}; try { j = await x.json(); } catch (e) {}
  return JSON.stringify({s: x.status, j});
""", {"b64": data})
check("POST /api/translate → 200", r.get("s") == 200, str(r))
check("回傳工作 id", bool((r.get("j") or {}).get("id")), str(r))
pump(lambda: bool(started), 5)
check("伺服器確實收到檔案並開始工作", bool(started))

print("4. 輪詢工作狀態")
jid = (r.get("j") or {}).get("id", "")
r = run_js("const x = await api('/api/job?id=' + id); return JSON.stringify({s: x.status, j: await x.json()})",
           {"id": jid})
check("GET /api/job → 200", r.get("s") == 200, str(r))

print("5. 上傳 PDF 走 PDF 流程；其他格式被擋下並說明")
pdf_bytes = b"%PDF-1.4\n%fake for routing test\n"
r = run_js("""
  const bin = new TextEncoder().encode(txt);
  const x = await api('/api/translate?name=' + encodeURIComponent('論文 A.pdf'),
    {method: 'POST', headers: {'Content-Type': 'application/octet-stream'}, body: bin});
  return JSON.stringify({s: x.status});
""", {"txt": pdf_bytes.decode()})
check("POST .pdf → 200", r.get("s") == 200, str(r))
pump(lambda: bool(started_pdf), 5)
check("交給 PDF 流程（不是 ePub 流程）", bool(started_pdf) and started_pdf[0].name == "論文 A.pdf",
      str(started_pdf))
r = run_js("""
  const x = await api('/api/translate?name=notes.txt',
    {method: 'POST', headers: {'Content-Type': 'application/octet-stream'}, body: new Uint8Array([1,2])});
  return JSON.stringify({s: x.status, j: await x.json()});
""")
check(".txt → 400 並說明支援的格式", r.get("s") == 400 and "pdf" in json.dumps(r, ensure_ascii=False).lower(), str(r))
r = run_js("return JSON.stringify({accept: document.getElementById('fileInput').accept, "
           "text: document.querySelector('.dz-main').textContent})")
check("選檔接受 .pdf", ".pdf" in r.get("accept", ""), str(r))
check("選檔接受 .html", ".html" in r.get("accept", ""), str(r))
check("拖放區文字提到 PDF 與 HTML", "PDF" in r.get("text", "") and "HTML" in r.get("text", ""), str(r))

r = run_js("""
  const bin = new TextEncoder().encode('<h1>Hello</h1><p>World.</p>');
  const x = await api('/api/translate?name=' + encodeURIComponent('頁面.html'),
    {method: 'POST', headers: {'Content-Type': 'application/octet-stream'}, body: bin});
  return JSON.stringify({s: x.status});
""")
check("POST .html → 200", r.get("s") == 200, str(r))
pump(lambda: bool(started_html), 5)
check("交給 HTML 流程", bool(started_html) and started_html[0].name == "頁面.html", str(started_html))

print("6. 翻譯服務提醒；選好檔案不立刻翻，按「開始翻譯」才送出")
def ui():
    return run_js("""
      await new Promise(r => setTimeout(r, 300));
      const t = id => document.getElementById(id);
      return JSON.stringify({
        bar: t('svcBar').hidden ? null : t('svcName').textContent + '|' + t('svcTag').textContent,
        barPaid: t('svcTag').classList.contains('paid'),
        confirm: !t('confirmCard').hidden, drop: !t('dropzone').hidden, job: !t('jobCard').hidden,
        name: t('confirmName').textContent, svc: t('confirmSvc').textContent,
        tag: t('confirmTag').textContent, detail: t('confirmDetail').textContent,
        warn: t('confirmWarn').hidden ? '' : t('confirmWarn').textContent,
        start: !t('startBtn').disabled, jobSvc: t('jobSvc').textContent});
    """)
def set_cfg(**kw):
    return run_js("const x = await api('/api/config', {method:'POST', headers:{'Content-Type':'application/json'},"
                  " body: JSON.stringify(cfg)}); await refreshServiceInfo(); return JSON.stringify({s: x.status})",
                  {"cfg": kw})
run_js("show('dropzone'); await refreshServiceInfo(); return '{}'")
u = ui()
check("首頁顯示目前翻譯服務：Google 翻譯（免費）", u.get("bar") == "Google 翻譯|免費" and not u.get("barPaid"), str(u))

n_epub = len(started)
r = run_js("""
  const dt = new DataTransfer();
  dt.items.add(new File([new Uint8Array([80,75,3,4])], '拖進來.epub'));
  document.dispatchEvent(new DragEvent('drop', {dataTransfer: dt, bubbles: true, cancelable: true}));
  return JSON.stringify({ok: true});
""")
u = ui()
check("拖放檔案後停在確認畫面", u.get("confirm") and not u.get("drop") and not u.get("job"), str(u))
check("確認畫面顯示檔名與將使用的服務", u.get("name") == "拖進來.epub" and u.get("svc") == "Google 翻譯"
      and u.get("tag") == "免費", str(u))
check("確認畫面時頂端提醒列不重複顯示", u.get("bar") is None, str(u))
time.sleep(1.0); pump(lambda: False, 0.5)
check("沒有按「開始翻譯」就不會送出", len(started) == n_epub, f"{len(started)} vs {n_epub}")
check("Google 時「開始翻譯」可以按", u.get("start"), str(u))

# API：沒選模型 → 不能開始；選了模型、沒金鑰 → 可以開始但提醒
set_cfg(service="openai-compatible", base_url="https://api.x.ai/v1", model="")
u = ui()
check("API 會標示「依用量計費」", u.get("tag") == "依用量計費" and "Grok" in u.get("svc", ""), str(u))
check("API 沒選模型時不能開始，並說明原因", not u.get("start") and "模型" in u.get("warn", ""), str(u))
set_cfg(model="grok-test")
u = ui()
check("選了模型後可以開始；服務名稱含供應商與模型",
      u.get("start") and u.get("svc") == "API・Grok（xAI）・grok-test", str(u))
check("沒存金鑰時提醒（但不擋）", "金鑰" in u.get("warn", ""), str(u))
run_js("show('dropzone'); return '{}'")
u = ui()
check("首頁提醒列也換成 API（計費標示）", (u.get("bar") or "").startswith("API・Grok") and u.get("barPaid"), str(u))
set_cfg(service="google-free")

# 再選一次檔案 → 切換成「僅譯文」 → 按開始 → 才送出並帶出 translated 模式
run_js("""selectFile(new File([new Uint8Array([80,75,3,4])], '按了才翻.epub')); return '{}'""")
ui()
run_js("""document.querySelector('.seg-btn[data-mode="translated"]').click(); return '{}'""")
ui()
run_js("document.getElementById('startBtn').click(); return '{}'")
pump(lambda: len(started) > n_epub, 5)
check("按「開始翻譯」後才送出", len(started) == n_epub + 1 and started[-1][0].name == "按了才翻.epub",
      str([p[0].name for p in started[n_epub:]]))
check("切換「僅譯文」後工作收到 output_mode=translated", started[-1][1] == "translated", str(started[-1]))
u = ui()
check("翻譯中顯示使用的服務", "Google 翻譯" in u.get("jobSvc", ""), str(u))

httpd.shutdown()
print()
print("全部通過 ✅" if not fails else f"有 {len(fails)} 項失敗 ❌")
sys.exit(1 if fails else 0)
