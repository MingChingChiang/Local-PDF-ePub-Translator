"""PDF 翻譯：真的啟動 PDF 工作行程與 BabelDOC，翻譯請求打到本機假 API（不連 Google）。

排版模型與字型（約 325 MB）放在 .pdf-engine-test/（gitignore）；
第一次跑會下載，之後重複使用。可用 DT_PDF_ENGINE_HOME 指到別處。
"""
import io, os, sys, json, time, shutil, signal, tempfile, threading, pathlib, http.server
ROOT = pathlib.Path(__file__).resolve().parent.parent
os.environ["DT_CONFIG_DIR"] = tempfile.mkdtemp(prefix="dt-cfg-test-")
os.environ["DT_CACHE_DIR"] = tempfile.mkdtemp(prefix="dt-cache-test-")
os.environ.setdefault("DT_PDF_ENGINE_HOME", str(ROOT / ".pdf-engine-test"))
sys.path.insert(0, str(ROOT))

import pymupdf
from engine import config as cfgmod, cache as cachemod
import app.server as S

TMP = pathlib.Path(tempfile.mkdtemp(prefix="dt-pdf-test-"))
S.WORK_DIR = TMP / "out"
fails = []
def check(label, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + label + ("" if ok or not detail else f"  （{detail}）"))
    if not ok: fails.append(label)

# ---------- 測試用 PDF ----------
PARAS = ["Deep learning has transformed natural language processing over the past decade.",
         "In this chapter we describe how attention mechanisms allow models to focus on relevant context.",
         "The results show a significant improvement in accuracy across all benchmarks."]
def make_pdf(path, pages=3):
    doc = pymupdf.open()
    for p in range(pages):
        page = doc.new_page()
        # 標題用粗體：確認粗體字也會換成 Iansui（Iansui 只有一種粗細）
        page.insert_text((72, 72), f"Chapter {p+1}: Learning to Listen", fontsize=18,
                         fontname="hebo")
        y = 110
        for i in range(9):
            # 每段文字都不同：段落重複的話，第二次起會直接取自快取，測不到限流
            t = f"Section {p+1}.{i+1}. " + " ".join(PARAS[(i + k) % 3] for k in range(3))
            page.insert_textbox(pymupdf.Rect(72, y, 520, y + 70), t, fontsize=11); y += 72
    doc.save(path)
    return path

def make_scanned(path):
    """只有圖片、沒有文字層的 PDF。"""
    src = pymupdf.open(make_pdf(TMP / "for-scan.pdf", 1))
    pix = src[0].get_pixmap(dpi=100)
    doc = pymupdf.open(); page = doc.new_page()
    page.insert_image(page.rect, pixmap=pix)
    doc.save(path)
    return path

PDF = make_pdf(TMP / "paper.pdf")

# ---------- 假的 OpenAI 相容 API ----------
# 譯文裡放一句真正的中文；「东」是 Iansui 沒有的字（簡體），用來測「保留原字形」
ZH = "深度學習改變了語言處理，「注意力」讓模型聚焦东。"
class Stub:
    requests = 0
    fail_after = None       # 第幾次請求之後開始回 429
    delay = 0.0
STUB_LOCK = threading.Lock()
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with STUB_LOCK:
            Stub.requests += 1
            n = Stub.requests
        if Stub.delay: time.sleep(Stub.delay)
        if Stub.fail_after is not None and n > Stub.fail_after:
            self.send_response(429); self.send_header("Retry-After", "1"); self.end_headers(); return
        user = body["messages"][-1]["content"]
        try:
            segs = json.loads(user)["segments"]
            content = json.dumps({"t": ["【譯】" + ZH + s for s in segs]}, ensure_ascii=False)
        except (ValueError, KeyError):
            content = "【譯】" + ZH + user
        out = json.dumps({"choices": [{"message": {"content": content}}]}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)
stub = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=stub.serve_forever, daemon=True).start()
CFG = {**cfgmod.load(), "service": "openai-compatible",
       "base_url": f"http://127.0.0.1:{stub.server_port}/v1", "model": "stub-model",
       "target_lang": "zh-TW", "rate_limit_waits": [1]}

def start_job(pdf, cfg=CFG, cancel_after_requests=None):
    d = TMP / "incoming" / os.urandom(4).hex(); d.mkdir(parents=True)
    src = d / pdf.name; shutil.copy(pdf, src)
    bid = cachemod.book_id_for(src)
    jid = S._new_job()
    t = threading.Thread(target=S.run_pdf_job, args=(jid, src, cfg)); t.start()
    return jid, bid, t

def run_job(pdf, cfg=CFG, timeout=600):
    jid, bid, t = start_job(pdf, cfg)
    t.join(timeout)
    return S._job(jid), bid

def book_db(bid): return cachemod.BOOKS_DIR / f"{bid}.db"
def alive(pid):
    try: os.kill(pid, 0); return True
    except OSError: return False

# ------------------------------------------------------------------
print("1. 完整翻譯一份 PDF")
t0 = time.time()
job, bid = run_job(PDF)
check("工作完成", job["state"] == "done", job.get("error") or "")
print(f"     （{time.time()-t0:.0f} 秒，{Stub.requests} 次請求）")
dual = pathlib.Path(job.get("output") or "/nonexistent")
mono = pathlib.Path(job.get("output_mono") or "/nonexistent")
check("輸出左右對照版 .bilingual.pdf", dual.exists() and dual.name == "paper.bilingual.pdf", str(dual))
check("輸出純譯文版 .translated.pdf", mono.exists() and mono.name == "paper.translated.pdf", str(mono))
if dual.exists() and mono.exists():
    d, m = pymupdf.open(dual), pymupdf.open(mono)
    check("頁數不變（3 頁）", d.page_count == 3 and m.page_count == 3, f"{d.page_count}/{m.page_count}")
    check("對照版是左右並排（寬度加倍）", abs(d[0].rect.width - 2 * m[0].rect.width) < 1)
    text = m[0].get_text()
    check("純譯文版裡是譯文", "【譯】" in text, text[:80])
    check("沒有加浮水印", "BabelDOC" not in d[0].get_text() + m[0].get_text())
    # 譯文字型固定用 Iansui：每個含中文的文字片段都要是 Iansui，粗體標題也一樣
    spans = [s for b in m[0].get_text("dict")["blocks"] for l in b.get("lines", [])
             for s in l["spans"] if any("\u4e00" <= c <= "\u9fff" for c in s["text"])]
    bad = sorted({s["font"] for s in spans if "Iansui" not in s["font"]})
    check("譯文字型是 Iansui（含粗體標題）", spans and not bad, f"其他字型：{bad}")
    check("完成訊息說明譯文字型是 Iansui，並提到改用文楷的字",
          job.get("font") == "ok" and "譯文字型：Iansui" in job.get("message", "")
          and "文楷" in job.get("message", ""), job.get("message", ""))
    check("頁面內嵌了 Iansui", any("Iansui" in f[3] for f in m[0].get_fonts()),
          str([f[3] for f in m[0].get_fonts()]))
    title = [s for s in spans if "Chapter" in s["text"]]
    check("標題也翻成中文並用 Iansui", title and all("Iansui" in s["font"] for s in title),
          str([(s["text"][:20], s["font"]) for s in title]))
    # 不只是改名：字形真的換成 Iansui 的；Iansui 沒有的字保留原字形（不是空白）
    from fontTools.ttLib import TTFont
    from engine import pdf_font
    def embedded_font(doc):
        for xref in range(1, doc.xref_length()):
            if "Iansui" in (doc.xref_get_key(xref, "FontName")[1] or ""):
                return TTFont(io.BytesIO(doc.xref_stream(pdf_font._ref(doc.xref_get_key(xref, "FontFile2")[1]))))
    def bounds(font, ch, cmap_font=None):
        cm = (cmap_font or font).getBestCmap()
        g = font["glyf"][font.getGlyphOrder()[(cmap_font or font).getGlyphID(cm[ord(ch)])]]
        g.recalcBounds(font["glyf"])
        return (g.numberOfContours != 0, getattr(g, "xMin", None), getattr(g, "yMin", None),
                getattr(g, "xMax", None), getattr(g, "yMax", None))
    emb = embedded_font(m)
    ia = TTFont(str(pdf_font.BUNDLED))
    lx = TTFont(str(pathlib.Path(os.environ["DT_PDF_ENGINE_HOME"]) / ".cache" / "babeldoc" / "fonts"
                    / pdf_font.SOURCE_FONT_FILE))
    if emb is None:
        check("找得到內嵌的 Iansui", False)
    else:
        same = all(bounds(emb, c, lx) == bounds(ia, c) for c in "深學語處「」")
        differs = any(bounds(lx, c) != bounds(ia, c) for c in "深學語處「」")
        check("內嵌字形和 Iansui 原檔一致（真的換了字形）", same and differs)
        check("Iansui 沒有的字（东）保留原字形、不是空白",
              ord("东") not in ia.getBestCmap() and bounds(emb, "东", lx) == bounds(lx, "东")
              and bounds(lx, "东")[0])
check("真的經過我們的翻譯後端（假 API 收到請求）", Stub.requests > 0)
check("段落數有回報", job.get("blocks", 0) >= 10, str(job.get("blocks")))
check("翻完、沒有失敗 → 快取已刪", not book_db(bid).exists())
check("工作行程已結束", not alive(job["worker_pid"]))
check("工作暫存資料夾已清掉", not any((TMP / "incoming").glob("*/out")))
check("BabelDOC 沒寫進使用者的 ~/.cache",
      not (pathlib.Path.home() / ".cache" / "babeldoc" / "working").exists()
      or not any((pathlib.Path.home() / ".cache" / "babeldoc" / "working").glob("paper*")))

print("1b. 簡體中文不套用 Iansui（Iansui 是繁體字型）")
jobcn, _ = run_job(make_pdf(TMP / "paper-cn.pdf", 1), {**CFG, "target_lang": "zh-CN"})
check("簡體工作完成", jobcn["state"] == "done", jobcn.get("error") or "")
if jobcn.get("output_mono"):
    fonts = [f[3] for f in pymupdf.open(jobcn["output_mono"])[0].get_fonts()]
    check("簡體輸出沒有 Iansui", not any("Iansui" in f for f in fonts), str(fonts))
    check("簡體完成訊息不提 Iansui", "Iansui" not in jobcn.get("message", ""))

print("2. 同名再翻一次 → 不覆蓋舊檔")
job2, _ = run_job(PDF)
check("第二份檔名加 (1)", pathlib.Path(job2.get("output") or "").name == "paper.bilingual(1).pdf",
      str(job2.get("output")))

print("3. 中途被限流 → 停下、保留快取；之後重跑會接續")
Stub.requests = 0; Stub.fail_after = 6
job, bid = run_job(PDF)
check("工作以錯誤結束", job["state"] == "error", job.get("state"))
check("說明會從中斷處繼續", "從中斷處繼續" in (job.get("error") or ""), job.get("error"))
check("被限流後很快就停（沒有每一段都重等一次）", Stub.requests <= 6 + 3, f"{Stub.requests} 次請求")
check("快取保留", book_db(bid).exists())
Stub.requests = 0; Stub.fail_after = None
job, _ = run_job(PDF)
check("重跑完成", job["state"] == "done", job.get("error") or "")
check("重跑時已翻好的段落取自快取", job.get("cached", 0) >= 6, f"cached={job.get('cached')}")
check("重跑完成後快取刪除", not book_db(bid).exists())

print("4. 取消 → 工作行程（含 BabelDOC 的子行程）全部結束")
Stub.requests = 0; Stub.delay = 0.5
jid, bid, t = start_job(PDF)
deadline = time.time() + 300
while Stub.requests < 2 and time.time() < deadline: time.sleep(0.2)
pid = S._job(jid).get("worker_pid")
S._update(jid, cancel=True)
t.join(30)
j = S._job(jid)
check("工作狀態為已取消", j["state"] == "error" and "已取消" in (j.get("error") or ""), j.get("error"))
check("工作行程已結束", pid and not alive(pid))
try:
    os.killpg(pid, 0); group_alive = True
except OSError:
    group_alive = False
check("整個行程群組都已結束", not group_alive)
check("取消後快取保留（可接續）", book_db(bid).exists())
Stub.delay = 0.0

print("5. 掃描版 PDF → 清楚的訊息")
job, _ = run_job(make_scanned(TMP / "scan.pdf"))
check("說明沒有文字層／掃描", job["state"] == "error" and "掃描" in (job.get("error") or ""), job.get("error"))
check("不會叫使用者「稍後重跑接續」（重跑也沒用）", "中斷處" not in (job.get("error") or ""), job.get("error"))

print("6. 金鑰傳遞不經過命令列")
import inspect
src_code = inspect.getsource(S.run_pdf_job)
check("Popen 參數只有直譯器與腳本路徑", "[sys.executable, \"-s\", str(PDF_WORKER)]" in src_code)

print("7. 原生檔案選擇視窗允許 PDF")
check("server 接受 epub 與 pdf", set(S.SUPPORTED_EXTS) == {"epub", "pdf"})
gui_src = (ROOT / "app" / "gui.py").read_text(encoding="utf-8")
check("檔案選擇視窗使用同一份清單", "setAllowedFileTypes_(list(srv.SUPPORTED_EXTS))" in gui_src)

stub.shutdown()
shutil.rmtree(TMP, ignore_errors=True)
print()
print("8. 內嵌字型的字形編號對不上原檔 → 不硬換（完成訊息會說明沒能套用）")
from engine import pdf_font
sw = pdf_font.GlyphSwapper(pdf_font.BUNDLED, pathlib.Path(os.environ["DT_PDF_ENGINE_HOME"])
                           / ".cache" / "babeldoc" / "fonts" / pdf_font.SOURCE_FONT_FILE)
try:
    sw.swap_font_bytes(pdf_font.BUNDLED.read_bytes()); check("對不上時拒絕替換", False)
except ValueError:
    check("對不上時拒絕替換", True)

print("全部通過 ✅" if not fails else f"有 {len(fails)} 項失敗 ❌")
sys.exit(1 if fails else 0)
