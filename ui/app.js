"use strict";
const TOKEN = window.DT_TOKEN ||
  new URLSearchParams(location.search).get("token") || "";
if (!TOKEN) console.error("沒有取得 token：API 請求會被拒絕");
const $ = (id) => document.getElementById(id);
const CUSTOM = "__custom__";
let pollTimer = null;
let currentJob = null;
let lastJobId = null;
let pendingFile = null;     // 選好、還沒按「開始翻譯」的檔案
let svcInfo = null;         // 目前設定的翻譯服務（給提醒與確認畫面用）
let outputMode = "bilingual"; // bilingual | translated

function renderOutputMode() {
  for (const btn of document.querySelectorAll(".seg-btn[data-mode]")) {
    const active = btn.dataset.mode === outputMode;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-pressed", String(active));
  }
}

const api = (path, opts = {}) =>
  fetch(path + (path.includes("?") ? "&" : "?") + "token=" + encodeURIComponent(TOKEN),
        { ...opts, headers: { "X-Token": TOKEN, ...(opts.headers || {}) } });

function show(which) {
  for (const id of ["dropzone", "confirmCard", "jobCard", "resultCard", "errorCard"]) {
    $(id).hidden = id !== which;
  }
  // 確認畫面與翻譯中各自顯示服務，頂端的提醒列就不重複
  $("svcBar").hidden = which === "confirmCard" || which === "jobCard";
}

/* ---------- 目前翻譯服務的提醒 ----------
   讓使用者送出前一定看得到「免費的 Google」還是「計費的 API」，避免選錯白花錢。 */
function providerName(base) {
  if (!base) return "";
  const preset = [...$("baseUrlPreset").options].find((o) => o.value === base);
  if (preset && preset.value !== CUSTOM) return preset.textContent.trim();
  try { return new URL(base).host; } catch (e) { return base; }
}

function describeService(c) {
  if ((c.service || "google-free") !== "openai-compatible") {
    return {
      paid: false, name: "Google 翻譯", tag: "免費",
      detail: "不需金鑰、不計費。非官方端點，大量內容可能被暫時限流（會自動等待續跑）。",
      block: "", warn: "",
    };
  }
  const base = (c.base_url || "").trim(), model = (c.model || "").trim();
  const prov = providerName(base);
  return {
    paid: true,
    name: "API" + (prov ? "・" + prov : "") + (model ? "・" + model : ""),
    tag: "依用量計費",
    detail: `端點：${base || "（未設定）"}　模型：${model || "（未選）"}`,
    // 缺網址或模型一定會失敗，不讓它開始；沒金鑰可能是本機服務，只提醒
    block: !base ? "尚未設定 API Base URL，請先到設定填寫。"
         : !model ? "尚未選擇模型，請先到設定選一個模型。" : "",
    warn: c.has_key ? "" : "這個端點沒有儲存金鑰：請求不會帶 Authorization（本機服務才可能不需要）。",
  };
}

function setTag(el, info) {
  el.textContent = info.tag;
  el.className = "svc-tag " + (info.paid ? "paid" : "free");
}

async function refreshServiceInfo() {
  try {
    const r = await api("/api/config");
    if (!r.ok) throw new Error("HTTP " + r.status);
    const c = await r.json();
    svcInfo = describeService(c);
    outputMode = c.output_mode === "translated" ? "translated" : "bilingual";
  } catch (e) {
    svcInfo = null;
  }
  renderServiceInfo();
  renderOutputMode();
}

function renderServiceInfo() {
  const info = svcInfo;
  $("svcName").textContent = info ? info.name : "（讀不到設定）";
  if (info) setTag($("svcTag"), info); else $("svcTag").textContent = "";

  $("confirmSvc").textContent = info ? info.name : "（讀不到設定）";
  if (info) setTag($("confirmTag"), info); else $("confirmTag").textContent = "";
  $("confirmDetail").textContent = info ? info.detail : "";
  $("confirmSvcBox").classList.toggle("paid", !!(info && info.paid));
  const warn = info ? (info.block || info.warn) : "讀不到目前的設定，請重新開啟 app。";
  $("confirmWarn").textContent = warn;
  $("confirmWarn").hidden = !warn;
  $("startBtn").disabled = !info || !!info.block;
}

/* ---------- 設定 ---------- */
function syncBaseUrlPair() {
  const sel = $("baseUrlPreset"), inp = $("baseUrl");
  const custom = sel.value === CUSTOM;
  inp.hidden = !custom;
  if (!custom) inp.value = sel.value;
}

/* ---------- 模型清單（與擴充功能相同：從端點的 /models 抓，可重新整理） ----------
   每個端點各記一份清單；清單中沒有的模型可選「自訂…」自己輸入。 */
let modelLists = {};

function normBase(u) {
  return (u || "").trim().replace(/\/+$/, "").replace(/\/chat\/completions$/, "").toLowerCase();
}

function renderModelOptions(selected) {
  const sel = $("modelPreset"), inp = $("model");
  const want = selected ?? inp.value.trim();
  const names = [...new Set([...(modelLists[normBase($("baseUrl").value)] || []), want].filter(Boolean))].sort();
  sel.innerHTML = "";
  for (const n of names) sel.add(new Option(n, n));
  sel.add(new Option("自訂…（手動輸入）", CUSTOM));
  sel.value = want && names.includes(want) ? want : CUSTOM;
  inp.value = want;
  syncModelPair();
}

function syncModelPair() {
  const sel = $("modelPreset"), inp = $("model");
  const custom = sel.value === CUSTOM;
  inp.hidden = !custom;
  if (!custom) inp.value = sel.value;
}

async function refreshModels() {
  const msg = $("modelsMsg"), btn = $("refreshModels");
  msg.textContent = "　讀取中…"; msg.style.color = "";
  btn.disabled = true;
  try {
    const r = await api("/api/models", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      // 用畫面上的即時值，還沒按儲存也能抓；金鑰欄留空＝用這個端點已存的金鑰
      body: JSON.stringify({ base_url: $("baseUrl").value.trim(), api_key: $("apiKey").value.trim() }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || "HTTP " + r.status);
    modelLists[normBase($("baseUrl").value)] = d.models;
    renderModelOptions();
    msg.textContent = d.models.length ? `　找到 ${d.models.length} 個模型` : "　端點沒有列出模型，請選「自訂…」輸入";
    msg.style.color = d.models.length ? "var(--ok)" : "";
  } catch (e) {
    msg.textContent = "　⚠ " + (e.message || e);
    msg.style.color = "var(--err)";
  } finally {
    btn.disabled = false;
  }
}

// 兩種服務各有適用情境，使用者自己決定；這裡只說明取捨與建議速率。
const SERVICE_INFO = {
  "google-free": {
    hint: "免費、不需金鑰。適合快速掌握一份文件在講什麼。" +
          "整本書等大量內容容易被暫時限流——被擋下時會自動等待並續跑，" +
          "已翻好的段落不會重複計費或重譯。",
    rpm: 20,
    rpmHint: "（Google 免費端點建議 20 以下；0＝不限制，但整本書很可能被擋）",
  },
  "openai-compatible": {
    hint: "需要金鑰，依用量計費。整段上下文一起翻，語氣與專有名詞較一致，" +
          "適合要仔細讀完的內容。",
    rpm: 0,
    rpmHint: "（依你的方案而定；0＝不限制）",
  },
};

function applyServiceVisibility() {
  const svc = $("service").value;
  const info = SERVICE_INFO[svc] || SERVICE_INFO["google-free"];
  $("apiFields").hidden = svc !== "openai-compatible";
  const h = $("serviceHint");
  if (h) h.textContent = info.hint;
  const rh = $("rpmHint");
  if (rh) rh.textContent = info.rpmHint;
}

// 切換服務時，若速率還是另一個服務的預設值就跟著換掉；
// 使用者自己調過的數字不要覆蓋。
function suggestRpmForService() {
  const box = $("rpm");
  if (!box) return;
  const cur = String(box.value || "").trim();
  const defaults = Object.values(SERVICE_INFO).map((i) => String(i.rpm));
  if (cur === "" || defaults.includes(cur)) {
    const info = SERVICE_INFO[$("service").value];
    if (info) box.value = String(info.rpm);
  }
}

async function loadConfig() {
  const r = await api("/api/config");
  if (!r.ok) return;
  const c = await r.json();
  $("service").value = c.service || "google-free";
  modelLists = c.model_lists || {};
  $("rpm").value = c.rpm ?? 0;
  $("targetLang").value = c.target_lang || "zh-TW";
  $("outputMode").value = c.output_mode === "translated" ? "translated" : "bilingual";
  $("outDir").textContent = "輸出位置：" + (c.output_dir || "");
  $("waits").value = (c.rate_limit_waits || [1, 2, 5, 10]).join(", ");
  $("cfgPath").textContent = c.config_path || "";

  const url = c.base_url || "";
  const opts = [...$("baseUrlPreset").options].map((o) => o.value);
  // 存過的網址若不在預設清單，落到「自訂…」並顯示輸入框，不能讓它消失
  $("baseUrlPreset").value = opts.includes(url) && url ? url : CUSTOM;
  $("baseUrl").value = url;
  syncBaseUrlPair();
  renderModelOptions(c.model || "");
  $("modelsMsg").textContent = "";
  applyServiceVisibility();

  $("apiKey").value = "";
  $("apiKey").placeholder = c.has_key
    ? "（此端點已存有金鑰，留空＝不變更）"
    : "留空＝不送 Authorization";
  $("keyHint").textContent = c.has_key ? "已儲存" : "";
}

async function saveConfig() {
  const body = {
    service: $("service").value,
    base_url: $("baseUrl").value.trim(),
    model: $("model").value.trim(),
    rpm: Number($("rpm").value) || 0,
    target_lang: $("targetLang").value,
    output_mode: $("outputMode").value,
    rate_limit_waits: $("waits").value,
  };
  // 空白代表「不變更既有金鑰」，不是「清空」
  const key = $("apiKey").value;
  if (key.trim() !== "") body.api_key = key.trim();

  const r = await api("/api/config", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const msg = $("saveMsg");
  if (r.ok) {
    msg.textContent = "已儲存";
    msg.style.color = "var(--ok)";
  } else {
    const e = await r.json().catch(() => ({}));
    msg.textContent = "儲存失敗：" + (e.error || r.status);
    msg.style.color = "var(--err)";
  }
  return r.ok;
}

/* ---------- 翻譯 ---------- */
function fmtSize(n) {
  return n >= 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1024)) + " KB";
}

// 選好檔案不立刻翻：先停在確認畫面，看清楚翻譯服務再按「開始翻譯」
async function selectFile(file) {
  if (!/\.(epub|pdf|html?)$/i.test(file.name)) {
    showError("只支援 .epub、.pdf 與 .html 檔案");
    return;
  }
  pendingFile = file;
  $("confirmName").textContent = file.name;
  $("confirmSize").textContent = fmtSize(file.size);
  $("startBtn").disabled = true;          // 讀到最新設定之前不能按
  show("confirmCard");
  await refreshServiceInfo();
}

async function startTranslate(file) {
  await refreshServiceInfo();             // 以按下當時的設定為準
  if (!svcInfo || svcInfo.block) { show("confirmCard"); return; }
  show("jobCard");
  $("jobName").textContent = file.name;
  $("jobSvc").textContent = "翻譯服務：" + svcInfo.name + "（" + svcInfo.tag + "）";
  $("barFill").style.width = "0%";
  $("jobStage").textContent = "上傳中…";
  $("jobMsg").textContent = "";

  let r;
  try {
    r = await api("/api/translate?name=" + encodeURIComponent(file.name) +
                  "&mode=" + encodeURIComponent(outputMode), {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream" },
      body: await file.arrayBuffer(),
    });
  } catch (e) {
    showError("無法送出檔案：" + e.message);
    return;
  }
  if (!r.ok) {
    const e = await r.json().catch(() => ({}));
    showError(e.error || ("伺服器回應 " + r.status));
    return;
  }
  currentJob = (await r.json()).id;
  lastJobId = currentJob;
  poll();
}

function poll() {
  clearTimeout(pollTimer);
  pollTimer = setTimeout(async () => {
    if (!currentJob) return;
    let j;
    try {
      const r = await api("/api/job?id=" + currentJob);
      if (!r.ok) throw new Error("找不到工作");
      j = await r.json();
    } catch (e) {
      showError("與背景程式失去連線：" + e.message);
      return;
    }
    $("barFill").style.width = (j.percent || 0) + "%";
    $("jobStage").textContent = j.stage || "";
    $("jobMsg").textContent = j.message || "";

    if (j.state === "done") {
      show("resultCard");
      $("resultText").textContent =
        `完成：${j.message}，共 ${j.requests} 次請求。\n輸出：${j.output}`;
      currentJob = null;
      return;
    }
    if (j.state === "error") {
      showError(j.error || "翻譯失敗");
      currentJob = null;
      return;
    }
    poll();
  }, 600);
}

function showError(text) {
  clearTimeout(pollTimer);
  currentJob = null;
  show("errorCard");
  $("errorText").textContent = text;
}

/* ---------- 事件 ---------- */
$("dropzone").addEventListener("click", () => $("fileInput").click());
$("dropzone").addEventListener("keydown", (e) => {
  if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("fileInput").click(); }
});
$("fileInput").addEventListener("change", (e) => {
  if (e.target.files[0]) selectFile(e.target.files[0]);
  e.target.value = "";
});
for (const ev of ["dragenter", "dragover"]) {
  $("dropzone").addEventListener(ev, (e) => {
    e.preventDefault(); $("dropzone").classList.add("over");
  });
}
for (const ev of ["dragleave", "drop"]) {
  $("dropzone").addEventListener(ev, () => $("dropzone").classList.remove("over"));
}
// 整個視窗都接受拖放（確認畫面也能直接換檔）；沒攔下的話 WebView 會直接開啟那個檔案
document.addEventListener("dragover", (e) => e.preventDefault());
document.addEventListener("drop", (e) => {
  e.preventDefault();
  if (!$("jobCard").hidden) return;      // 翻譯中不接受新檔案
  const f = e.dataTransfer && e.dataTransfer.files[0];
  if (f) selectFile(f);
});

$("startBtn").addEventListener("click", () => { if (pendingFile) startTranslate(pendingFile); });
$("confirmOther").addEventListener("click", () => $("fileInput").click());
for (const btn of document.querySelectorAll(".seg-btn[data-mode]")) {
  btn.addEventListener("click", () => {
    const next = btn.dataset.mode === "translated" ? "translated" : "bilingual";
    if (next === outputMode) return;
    outputMode = next;
    renderOutputMode();
    api("/api/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ output_mode: outputMode }),
    }).catch(() => {});
  });
}
async function openSettings() {
  $("saveMsg").textContent = "";
  await loadConfig();
  $("settings").returnValue = "";        // 否則按 Esc 關閉會沿用上次的「儲存」
  $("settings").showModal();
}
$("svcChange").addEventListener("click", openSettings);
$("confirmChange").addEventListener("click", openSettings);

$("settingsBtn").addEventListener("click", openSettings);
$("errSettings").addEventListener("click", openSettings);
$("service").addEventListener("change", () => {
  applyServiceVisibility();
  suggestRpmForService();
});
$("baseUrlPreset").addEventListener("change", () => {
  syncBaseUrlPair(); loadKeyHint(); $("modelsMsg").textContent = "";
  // 換端點：原本選的模型若不在新端點的清單裡就清掉，避免拿別家的模型名稱去呼叫
  const cur = $("model").value.trim();
  renderModelOptions((modelLists[normBase($("baseUrl").value)] || []).includes(cur) ? cur : "");
});
$("baseUrl").addEventListener("change", () => { loadKeyHint(); renderModelOptions(); });
$("modelPreset").addEventListener("change", () => {
  syncModelPair();
  if ($("modelPreset").value === CUSTOM) $("model").focus();
});
$("refreshModels").addEventListener("click", refreshModels);

async function loadKeyHint() {
  // 切換端點時提示該端點是否已存金鑰
  const r = await api("/api/config");
  if (!r.ok) return;
  const c = await r.json();
  const cur = ($("baseUrl").value || "").trim().toLowerCase().replace(/\/+$/, "");
  const known = (c.known_endpoints || []).includes(cur);
  $("keyHint").textContent = known ? "此端點已存有金鑰" : "";
  $("apiKey").placeholder = known
    ? "（留空＝沿用已存金鑰）" : "留空＝不送 Authorization";
}

$("settings").addEventListener("close", async () => {
  if ($("settings").returnValue === "save") await saveConfig();
  await refreshServiceInfo();            // 提醒列與確認畫面跟著更新
});
$("saveBtn").addEventListener("click", () => { $("settings").returnValue = "save"; });

$("cancelBtn").addEventListener("click", async () => {
  if (currentJob) await api("/api/cancel?id=" + currentJob, { method: "POST" });
  $("jobStage").textContent = "取消中…";
});
$("revealBtn").addEventListener("click", async () => {
  // 結果卡片顯示時 currentJob 已清空，改用最後一次的輸出路徑
  if (lastJobId) await api("/api/reveal?id=" + lastJobId);
});
$("againBtn").addEventListener("click", () => { pendingFile = null; show("dropzone"); });
// 再試一次：回到同一個檔案的確認畫面（被限流後重跑會從中斷處接續），沒有檔案才回首頁
$("errAgain").addEventListener("click", async () => {
  if (pendingFile) { show("confirmCard"); await refreshServiceInfo(); }
  else show("dropzone");
});

refreshServiceInfo();

$("revealCfg").addEventListener("click", () => api("/api/reveal_config", { method: "POST" }));
